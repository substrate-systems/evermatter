## Context

Offload admits an original against the media allowance in three steps:

1. **Admission**, before encryption: the owner total and the versions of equal bytes that offload may reuse (`_reuse_walk_inputs`).
2. **The protection hold** (`media_store_protect`): the total again, before the upload name is protected.
3. **The publication hold** (`media_store_publish`): the total again, after the upload and before the reference is written.

Each step reads the owner total with `media_allowance.reference_usage`. The function walks each note header on disk while it holds the mutation boundary. The offload scan, refusal checks, and `take_census` can use the same walk. A save waits behind the walk and can time out.

The batch census (`OffloadBatch`, 2026-10-30) shares one walk across a run of members. It keeps the walk's hold, and each media worker process starts a new batch.

The physical binding projection (`media_bindings`) holds one row per bound original: its companion, digest, size and the reference in the selected store. Eviction and the retained-store drain read it. Its checkpoint records a generation, completeness, the policy, and in store mode the store revision and audit position it has followed. In store mode, every write of a page records an audit row (`vault_store/write.py:1237`), and `follow_store` replays those rows into the projection. `current()` holds only when the projection is complete, at the current policy, and at the store's revision and audit head. After any save, the derivation drain raises the store revision with no audit row, so that comparison fails until a whole rebuild. D8 drops the revision from it.

File and line citations point at `main` before this change (commit `c1c4a6c37`), except where they name a function that this change adds.

Load target: 20,000 pages (`make-vault-store-canonical`) and 100,000 visual rows (`add-face-search`). A binding is one companion page, so this design proves its costs at 100,000 bindings.

## Scope

This change covers store mode only, except D9, which covers both modes. `make-vault-store-canonical` D15 makes store mode the default and then the only canonical mode. In store mode the audit trail names every changed page, so the projection follows changes without its own invalidation paths. In file mode no trail exists: a projection there would need a withdraw at each start, a reconcile path for lost watcher events, and rebuilds that race companion writes. A vault in file mode keeps today's owner census and `OffloadBatch` until file mode stops being a canonical mode. **Known limit:** in file mode, offload still holds the boundary for the census walk. This change does not fix it.

Store mode is opt-in until `make-vault-store-canonical` D15 step 1 makes it the default. Until then this change serves the vaults that opted in; after it, every vault.

Offload chooses its path by the store mode that it reads before admission. A mode change before a later hold makes that hold return the job with `MEDIA_STORE_BUSY`.

## Goals / Non-Goals

**Goals**

- In store mode, no walk of the notes runs while offload holds the boundary, on a vault with an allowance.
- The allowance decides as the census decides, and offload reuses only a version that the census would have offered.
- Each change that can bind or release a version reaches the owner total before offload relies on it.

**Non-goals**

- The allowance's rules, the refusal codes and the status fields stay as they are.
- A vault with no allowance keeps the path that `#3382` gave it.
- File mode keeps its census. Two shared changes reach it: D9, and an upload ticket that the before-body check refuses stays usable (D5).
- Eviction's use of the projection does not change, apart from the shared changes in D3, D4, D6, D7, D8 and D9. D8 also fixes an existing stall of eviction in store mode.
- Other long holds of the vault boundary, such as capture commits, belong to write-admission work outside this change. Task 4.2's check of the installed service covers media holds only.

## Decisions

### D1. The owner total comes from the binding projection

Offload reads the owner total in one ledger read transaction, outside any boundary. The read returns:

- the checkpoint and the side table's generation (D3);
- the last failed rebuild, if one is recorded (D4);
- the total: the sum of plaintext sizes over the distinct versions `(object, version)` that the binding rows and the side table's counted rows name (below);
- a conflict count: the versions named with two digests, sizes or references, as `media_allowance._consistent` refuses. A count above 0 makes the total unknown. It is a count, not a flag, so upload admission can correct it for the pages that it derives (D5);
- the unknown rows of the side table, up to five, with their reasons;
- the reuse candidates (below).

**The aggregate.** A binding row holds a reference only in the selected store: `from_page` sets it to NULL for another store (`media_bindings.py:319-320`). A change of store changes the policy key, so the projection is not current until a rebuild. The aggregate therefore has no store filter:

```sql
SELECT COUNT(*), COALESCE(SUM(size), 0), COALESCE(SUM(conflict), 0) FROM (
  SELECT MIN(size) AS size,
         MIN(size) <> MAX(size) OR MIN(sha256) <> MAX(sha256)
           OR MIN(reference) <> MAX(reference) AS conflict
  FROM media_bindings
  WHERE reference IS NOT NULL
  GROUP BY json_extract(reference, '$.object'), json_extract(reference, '$.version'))
```

A partial covering expression index serves it: `(json_extract(reference, '$.object'), json_extract(reference, '$.version'), size, sha256, reference) WHERE reference IS NOT NULL`. SQLite then reads the index in order, with no sort and no table lookup. Task 3.4 records the plan on SQLite 3.45, the system SQLite that CI runs. Every reference is written by `json.dumps` (`media_bindings.py:326`), so the expressions never fail on a row.

The aggregate also adds counted side versions with no binding and detects disagreements between the two tables. A rebuild computes these figures from the staged rows. It publishes one running byte total and conflict count with the projection's checkpoint. An index on `(sha256, size)` serves the reuse slice.

Each audit replay calculates the changed figures from a pinned ledger read before it writes. The writer rechecks the checkpoint, audit identity, side generation and total stamp inside its ledger transaction before applying those changes. In store mode it publishes under writer authority and the ledger's writer slot, without the vault boundary (D8). It updates a binding in place when the original and its companion remain the same. It removes obsolete bindings and their policy rows.

One write transaction advances the bindings, side rows, occurrences, total and checkpoint. Changes to counted side rows outside the store also adjust the total. A change with no versions advances the checkpoint without scanning the bindings. A reader uses a total only with the exact complete checkpoint and side generation that wrote it. The covering aggregate serves as an independent check outside the request path.

Count occurrences per version, source table and distinct size, digest or reference. The index can seek to the smallest and largest value of each attribute without reading every filing for a shared version. For a read-only audit suffix, subtract occurrences from affected paths and add occurrences from the derived rows in memory. For each extremum, the search skips at most the distinct values the suffix removes. Choose the charged size from bindings when any exist. Compute disagreement across the union of both sources and count it once per version. Publish the occurrence counts and conflict witnesses with the same checkpoint as the scalar total.

Index the conflicting versions with their witness paths. Read a limited number of witnesses, also when a suffix resolves some conflicts. Read reuse candidates through the digest and size index with a bounded search for distinct versions. A candidate outside that search is absent from reuse, so its upload follows the normal allowance checks. A legacy or incomplete projection keeps the existing wait or unknown outcome. A guarded read never builds the running total or scans the covering index.

**Reuse candidates.** Up to 8 distinct versions (`_REUSE_CANDIDATE_LIMIT`) whose binding row has the original's digest, size and key version (`$.key_version`), one row each. The query excludes two kinds of row:

- a displaced row, which `_fill_displaced` keeps when no canonical row exists. Its companion has a counted row in the side table, so a `NOT EXISTS` on the side table's companion path excludes it.
- a companion under Trash, by the Trash folder's path prefix.

The census excludes both kinds from reuse today. The candidates then pass the existing chain: `damaged_among`, `_live_filing`, `_head_failure`, the protection hold's re-check and `has_quarantined`. A damaged candidate leaves this read's slice and still counts, as `skip_reuse` does today.

**New behaviour: a stale candidate is skipped.** Today, a candidate whose filing no longer matches makes the whole census unknown for that admission (`media_store.py:1631-1632` and `2366-2367`). Now offload skips the candidate and tries the next one, because the total comes from the projection, and the hold reads it again when it moved.

The offload scan, the refusal check, the refusal status, upload admission and the import window status read the same total, once, before they take their own holds. In store mode `take_census` and `recorded_census` become this read.

**Decision: lag within the upload bound never admits an upload.** Outside offload, upload admission is the only reader that decides on the total. The refusal status and the import window status only report it. In store mode, upload admission computes the total at the store's head read-only: it applies the audit suffix to the published total in memory, takes no boundary and publishes nothing (D5). So it decides on a total that is exact at that head, as today's confirmed census is. Ordinary lag therefore never admits an upload that does not fit. A suffix longer than 1,536 rows gets a busy answer with a retry hint when the check runs before the body arrives. After the body has arrived, such a suffix admits the upload as unknown (D5). Otherwise only a genuine unknown admits an upload: a projection that needs a rebuild, a failure, or an unknown row. In file mode, including a hosted cell in file mode, upload admission keeps today's census path unchanged: the recorded census decides, and a fresh census confirms a refusal (`media_store.py:1673-1678`).

### D2. The checks under the boundary

Before each protection and publication hold, offload follows until the projection lags the audit head by 32 rows or fewer (`HOLD_FOLLOW_ROWS`, one publication batch). Saves that land between that follow and the hold then have the rest of the hold's 256-row replay as headroom. Each guarded publication writes at most 32 audit rows. A round that another writer of the projection wins (RACED) does not end the catch-up: offload follows again, within the same bound. Offload follows at most 2,048 rows before it returns `MEDIA_STORE_BUSY` for a larger remaining backlog. A follow error, a publication `ValueError` included, returns the job as a `MEDIA_STORE_BUSY` wait. A stalled follow (D4) returns at once, and the hold then reads the total as unknown.

Under each hold, offload:

1. checks the store mode, which must equal the mode read at admission;
2. checks the projection and reads its matching total stamp in one ledger snapshot (D8);
3. when the projection is complete, at the current policy and behind the audit head by 256 rows or fewer, corrects the total from that suffix without a ledger write;
4. follows D5 if the stamped total or the bounded suffix is unavailable.

Under a hold, offload walks no notes for the allowance, and it corrects the total from at most one read-only batch of 256 audit rows. A refusal that the scan or the refusal check keeps stands until the next scan, as `#3382` made it for a refusal recorded during the scan's walk.

### D3. The projection counts what the census counts

**One per-page rule.** The census's per-page rule (`media_allowance.bound_references`, the block at `media_allowance.py:231-260`) moves into one function that the census walk, the rebuild and every delta call. For a page, it answers: no reference; a counted reference, with its binding and whether it is displaced; or unknown, with a reason.

**The side table** is keyed by companion path. It holds what the rule answers for a page whenever the binding rows cannot hold it:

- **counted:** every confirmed displaced reference, also when `_fill_displaced` keeps a binding row for its original; and a reference that the rule counts on a page whose binding `from_page` does not derive.
- **unknown:** every failure that the rule can tie to one page:
  - a page that does not parse, unless it can name no original (D9);
  - a stored reference that is malformed (`media_allowance.py:240-241`);
  - a reference in the selected store with no valid binding (`media_allowance.py:246-247`);
  - a displaced reference that the ledger does not confirm;
  - the four cases where the projection is stricter than the census (below).

A page whose canonical binding row holds the counted reference gets no side row. Every confirmed displaced page gets a counted side row, so D1's reuse slice excludes the displaced binding row by its companion. `from_page` today returns None for a page with `stored_object` but no binding (`media_bindings.py:289-294`), and `_fill_displaced` (`media_bindings.py:871`) keeps one row per original, so either kind would be missed without the side table.

**An unknown row does not stop publication.** The rebuild goes on past the page, records the row and publishes. The allowance then reads the total as unknown and names up to five such pages (D5). A governed fix of the page replaces its row through the delta, with no rebuild.

**The eviction flag.** An unknown row carries a flag that is set exactly when the file-mode rebuild raises on its page:

- `from_page` raises (`media_bindings.py:289-316`): a page that does not parse and may name an original (D9), an incomplete identity, an unsafe path, a placement that cannot be resolved (`trash_metadata.py:446-480`), or an incomplete recovery reference on a bound page;
- `_confirm_displaced` raises on a displaced reference that the media ledger does not record (`media_bindings.py:864-865`);
- `_retire_census` raises on a Trash retirement whose witness no longer holds (`media_bindings.py:879-916`);
- the rebuild raises on an extant companion that lost its binding (`media_bindings.py:811-824`), or on two companions that bind one original (`media_bindings.py:834-835`).

The flag covers only these deterministic faults, which raise `ValueError` or `UnicodeError`. Every other class is a race or a read failure, never a page fault:

- `OSError`, `sqlite3.Error`, `held_fs.HeldFsError`, `RecursionError` from a configuration or placement nested too deep, and a store read error (`CollectionStoreError`, `CollectionStoreUnavailable`; the classes that `_policy_ready` already catches, `media_bindings.py:994-995`);
- a reserved-path read error other than `MISSING`;
- in store mode, a disagreement between the snapshot's record of a placement and its bytes on disk (below);
- a Trash placement that changed during the read. `PlacementCensus.require_current` raises it as a `ValueError` today (`trash_metadata.py:482-487`, called from `media_bindings.py:306-307`). The code raises it as a distinct type, `PlacementChanged`, a subclass of `ValueError` so that today's handlers still catch it, and the classifier tests that type before the `ValueError` class. No rule matches message text.

A `RecursionError` from the page's own front matter is the exception: the same bytes fail on every read, so the classifier gives the page the same answer as a page that does not parse. The save path accepts mappings nested deeper than the custody parser can read, so this case is reachable.

The code raises the store-mode disagreement as `PlacementChanged` too, with the placement's path. These classes live in one tuple that the classifier, the rebuild, `_policy_ready` and upload admission (D5) import. `_policy_ready` catches that tuple plus `ValueError`, for a malformed configuration, as it does today (`media_bindings.py:994`). `reserved_paths.ReservedPathLeafError` and `held_fs.HeldFsError` derive from `Exception` (`reserved_paths.py:318`, `held_fs.py:37`), so a caller that catches only `OSError` and `ValueError` would miss them.

In a rebuild, such an error fails the whole rebuild, which D4 records and retries. In a follow or a delta, it leaves the projection lagging (D7), and the next follow replays the rows. A race that never settles becomes a stalled follow (D4).

**Where a page or a binary is read.** In store mode, the per-page rule asks the follow's or the rebuild's snapshot about every file that the store owns, anywhere in its call graph. Disk alone answers only for a file that the store does not own.

- **A page that the store owns** is read from the snapshot, by the pattern of `store_read.owned_bytes` (`trash_metadata.py:575-581`).
- **Whether a binary that the store owns exists**, with its hash and size, comes from the snapshot's binary records. `store_binaries` holds the path, hash, size and revision of each binary (`collection_store/schema.py:1026-1031`). Every binary write records its audit row in the commit (`vault_store/write.py:1370-1402`). The snapshot answers one path by primary key and many in batches (`vault_store/read.py:304-345`). This covers `object_key`'s check of a pooled original (`media_bindings.py:231-235`) and the checks of the old original path in `retired_source` (`trash_metadata.py:436-443`) and `_retire_census` (`media_bindings.py:896-902`).
- **A `.meta.json` placement** is a binary that the store owns (`vault_store/ownership.py:92`). The snapshot records its hash but not its bytes, so its bytes come from disk and must match that hash.

For a plain binary, the snapshot record is the whole answer: the check never touches disk and hashes no original. Only a placement is read from disk and compared with its recorded hash. A placement that the snapshot records but disk lacks or holds with other bytes, or one that disk holds without a record, is a race. A Trash move shows how. Its commit records the moved placement, and the files move only after the commit (`delete_directory.py:898`). A rename that fails stays for the projector (`vault_store/binaries.py:144-145`, `:207`), which writes no audit row. Without this rule, a follow would read the moved Trash page from the snapshot and find no placement on disk. It would then record a flagged row for a placement without trust (`trash_metadata.py:480`), which no later audit row clears. With it, the race leaves the projection lagging in a follow, and the next follow replays the rows; once the projector has moved the file, the replay succeeds. In a rebuild, the race is a whole failure, and D4 retries it at the next sweep. Each race names its placement's path: the follow logs it as the reason that it lags, and the rebuild records it as a blocker. So a disagreement that never resolves names its file.

Two consequences for pages:

- `_retire_census` reaches its read of the source companion (`media_bindings.py:910`) only when the snapshot holds that companion (`:894-895`, `:903-904`). A disk copy that lags it, missing or with an older body that lacks the witness, fails today's rebuild, and under the new classifier it would get a flagged row by mistake. The snapshot read removes both.
- `from_page` reaches `placements.retired_source`, then `_confirmed_by_trash` and `reference_companion` (`trash_metadata.py:525-551`), which reads the Trash companion from the snapshot. A Trash companion that the store has deleted is then absent, so the delta does not take the source as retired, whatever disk still holds.

In `require_current`'s reopen of a placement (`trash_metadata.py:484`), `MISSING` means that the placement changed, a race classed with `PlacementChanged`.

`from_page` returns None for an unbound page, also when its reference is malformed (`media_bindings.py:291-294`), so such a page's row has no flag. Nor does a row of a page that the store does not own. `current()`, which eviction and the retained-store drain call, is false while a flagged row exists, so they stop where they stop today. When the drain census stops there (`media_store.py:4786`), it names up to five flagged pages, as it names blockers after a failed rebuild (`media_store.py:4766-4781`).

**Rebuild and deltas.** A rebuild fills the side table. A delta replaces the side rows of each page that it writes or deletes. It touches no other page's row, except for two companions that bind one original (below). A delta that reads a displaced page withdraws the projection until a rebuild, through D7. **Known limit:** each later write to a displaced companion, such as an extraction or governance rewrite, withdraws it again, and each rebuild walks every store page; meanwhile offload waits and uploads admit as unknown. Displaced companions arise only when a Trash or recovery move leaves a reference whose original moved, so this change keeps the simple withdraw and leaves confirming such a page from the media ledger in the follow, as the sweep's check of pages the store does not own already does, to a follow-up. A delta that reads a page with a deterministic fault, such as one that binds an original and does not parse, deletes that page's binding rows and writes its unknown row with the eviction flag set, with no withdraw. Each delta and rebuild writes the generation that the side table matches. The allowance reads the projection as current only when that generation equals the checkpoint's.

**Pages the census skips.** The census walk skips reserved families and linked files (`reserved_paths.py:3161-3168`). The store owns some reserved families as pages (`vault_store/ownership.py:57`, `:72`), so the rebuild and the deltas skip every page in a reserved family, as the census does.

**Pages the store does not own.** The census walks three kinds of page that the store does not own (`vault_store/ownership.py:82-110`), so the audit trail never names them:

- a page under a dot-named folder;
- a sync conflict copy;
- a page in a Records or Planning layer.

The rebuild and a check at each store sweep (D4) read these pages on disk, outside the boundary, with the census's tree reader and the per-page rule. They store only side rows, never binding rows, for such a page. The walk works as follows:

1. It reads the header of each page that the store does not own, and lists the other entries without reading them.
2. It passes `entry_changed` (`reserved_paths.py:3035-3041`), because without it any save during the walk ends the walk (`reserved_paths.py:3319-3327`).
3. It ignores a reported change to a path that the store owns, which the audit trail covers.
4. After the walk, it reads each changed page that the store does not own once more.

The check compares the side rows it read with the published ones. It replaces the rows that differ in one ledger transaction under writer authority, as a delta does, and does not advance the canonical commit generation. Like a delta, it moves the checkpoint's generation and writes the side table's. A rebuild that read the pages before a check that changed their rows discards its result: those rows, which no follow writes, tell the check apart from a follow (D6). A check that fails, because a page kept changing or a read failed, keeps the projection and its residual window, and runs again at the next sweep. A walk race never withdraws the projection. In a rebuild, a page that kept changing gets an unknown row, which the next sweep's check replaces.

Between two sweeps, a change to such a page is not counted. The collection store, which writes the Records and Planning layers, never writes a stored reference (no `collection_store/` module names `stored_object`). So a stored reference on such a page comes from an outside writer, such as a sync tool or a hand copy.

**Where the projection is stricter.** Today's rebuild fails where the census counts in four cases:

- two canonical companions that bind one original;
- an extant companion that lost its binding;
- a Trash retirement whose witness no longer holds;
- a page of another store whose placement cannot be resolved.

Each now gives its page an unknown row. The total is unknown and names the page, and none of the cases makes it smaller. Eviction already stops on each of them. Two companions that bind one original get a row each, which names the original. A delta that writes or deletes either of them reads again every page whose row names that original.

### D4. Tracking and recovery in store mode

- `_tracks_bindings` (`media_bindings.py:102`) is also true in store mode when a valid allowance is configured (`media_allowance.configured`). In file mode it keeps today's rule.
- **Where recovery runs.** The watcher's reconcile thread runs `media_bindings.recover` after each store sweep's import (`file_watcher.py:2044-2058`), at each reconcile interval (300 s, 900 s when quiet). After the sweep at start, it runs once the seed is published (`file_watcher.py:2829-2833`), so a rebuild never delays activation. In store mode the watcher's media reconcile does not run (`file_watcher.py:1916-1917`), so today `recover` runs only from the start scan and only for a pooled vault. Only the serving process rebuilds, apart from the retained-store drain census below.
- **An upload past the bound wakes a follow.** An upload check that meets a suffix past 1,536 rows wakes a follow-only pass on the reconcile thread (D5), whether it answers busy or admits as unknown. That pass runs only after the seed is published.
- **No rebuild in the startup sequence.** In store mode, `enqueue_offloads` (`media_store.py:1280`) follows the trail and no longer runs `recover`. The start scan (`server_runtime.py:1372`) therefore waits for no rebuild, and the first sweep after start rebuilds. In file mode, `enqueue_offloads` keeps today's `recover`.
- **Follow before rebuild.** In store mode, `recover` reads the audit head when its pass starts and follows the trail to that head, round after round, with no round bound. It then ends the pass, and the next sweep follows the rows that landed meanwhile. It reads each round outside any lock and publishes it in one ledger transaction under writer authority, without the vault boundary (D8). Only offload's follow before a hold keeps D2's bounded audit window. `recover` then rebuilds only for a reason that the projection owns:
  - the projection is not complete;
  - it records another policy, as after a configuration change. `policy_key` covers the media configuration that the binding rows depend on, so a new allowance size alone changes nothing and needs no rebuild;
  - it records no audit position, as a pooled vault's projection from file mode does;
  - the audit row at its recorded position is not the one that it followed, or no identity record exists, as after an upgrade from the code before this change (D8);
  - the side table's generation differs from the checkpoint's, as when the side table is new or the old code wrote the projection;
  - a configured allowance requires a running total, and that total is missing or its stamp does not match the projection;
  - the follow cannot advance, because it withdrew the projection (D7, D8).

  The first three make `follow_store` return early without a withdraw (`media_bindings.py:531-532`). A projection that only lags the head, a flagged unknown row (D3) and a pending-outside mark (D8) never start a rebuild. A round that loses its publication race to another writer of the projection ends the pass without a rebuild, and the next pass follows again. Today `recover` rebuilds whenever the projection is not current (`media_bindings.py:937-942`).
- **A follow that stays stuck.** A follow that lags at the same audit row is counted, pass by pass, in its own meta key with the row's identity, the time of the first pass and the last pass's causes. The stall stands after 3 passes (`STALL_PASSES`) and 10 minutes (`STALL_SECONDS`), so a race that settles on its own, such as a Trash rename the projector still owes, is never named. A pass at another row starts a new count. Any publication deletes the record. The causes name the file that the error carries, else the page being read. A failure of the round's publication names the media ledger and its reason, never the round's pages, which are healthy. A busy ledger costs only that pass's count, because the follow never waits on the ledger. A stall that stands is reported only while its row is still the projection's recorded position. It is a separate key from the failed rebuild's record, which is keyed by a generation that a stuck follow never moves.
- **The drain census is the one rebuild outside the store sweep.** The retained-store drain's census in the media worker rebuilds the projection, as it does today in both modes. It needs the rebuild's census of displaced filings, which no published table holds, and a vault that tracks no bindings has no sweep rebuild to wait for. It runs at most once an hour, and the rebuild lock serializes it with the serving process's rebuild.
- **The record of a failed rebuild** moves from process memory (`_failed_census`) to the media ledger, where the media worker process reads it.
  - A rebuild fails as a whole on a race or a read failure, the classes that D3 lists. It may come from the store snapshot, the media ledger, a Trash placement read (`trash_metadata.py:403-418`), the walk of pages that the store does not own, or a Trash placement that changed during the walk. Such a failure is recorded and retried, as below. A deterministic fault of one page, a `ValueError` or `UnicodeError` including the displaced handling, is an unknown row instead (D3).
  - The record holds the generation and up to five blockers (`BLOCKERS_SHOWN`), which status and offload's refusal name (D5). A blocker is a note or file that the rebuild could not read, with its reason cut at `REASON_MAX_CHARS`.
  - In store mode, `recover` retries a whole failure at the next sweep, so at most one rebuild runs per sweep interval. The failure becomes due at the next store sweep, not at each `recover` call: a call from elsewhere, such as protection planning (`media_protection_work.py:154-155`), does not retry it. It also retries when the generation moved, and once after start for a record that an earlier service process wrote.
  - A named blocker clears only when a rebuild publishes. A named unknown row clears only through a rebuild, a delta on its page, or, for a page that the store does not own, the sweep's check (D3). An unrelated save does neither and starts no rebuild. In store mode a save reaches the projection only through the follow, which leaves a projection that is not complete alone, and through the seam's invalidation, which does nothing in store mode (D7). So the save does not move the generation.
  - In file mode, `recover` keeps today's rule: it retries when the generation moved, and once after start.
- **Known limit: a rebuild holds up outside edits.** Every store-mode rebuild runs on the reconcile thread that also imports outside edits, so those imports wait until it ends. A rebuild that keeps failing runs again in full at each sweep, and each run reads every store page. The record names the blockers, so the owner can see what to repair.
- **Known limit: no store sweep, no projection.** `recover` runs only after a store sweep succeeds. A vault in store mode whose watcher is disabled (`EXOMEM_DISABLE_FILE_WATCHER`) or fails to build never builds the projection: offload waits and upload admission admits as unknown. Such a vault also imports no outside edits.

### D5. A total that is not current: wait, or unknown

When offload reads the total:

- **A failed rebuild is recorded and not yet due for a retry (D4):** offload refuses with `MEDIA_ALLOWANCE_UNKNOWN` and the blockers, and keeps retryable demand, as the census does today.
- **The projection is current, and an unknown row or a conflict makes the total unknown:** offload refuses in the same way and names up to five pages.
- **A follow stall stands (D4):** the total read answers unknown with the stall's named files. Offload refuses with `MEDIA_ALLOWANCE_UNKNOWN` and names them, and keeps retryable demand. Upload admission admits as unknown instead of answering busy, so a stuck row never turns into endless 503 answers.
- **The projection is not current for another reason:** offload raises `MEDIA_STORE_BUSY`. The worker returns the job without spending an attempt, with the queue's existing backoff (60 s, doubling to 15 minutes). The refusal status reports the total as being counted. Upload admission admits as unknown, as it admits on an unknown total today. Today's store-mode path would refuse through its recorded census and a confirming walk; this change accepts that difference, because offload checks the allowance again before any byte reaches the store.
- **Upload admission** decides read-only at the store's head (below).

**Upload admission takes no boundary and writes nothing.** The upload request runs it on a worker thread (`server_transfer.py:90-91`). It must not follow the trail: a follow round writes the ledger, and a round that loses its publication race would leave the upload deciding on lag. In store mode upload admission instead computes the total at the store's head, in memory:

1. It reads the checkpoint, the identity record (D8) and the D1 read in one ledger read transaction. It then opens one store snapshot, whose head is at or past that cursor.
2. It requires the allowance kind of `current()` at the cursor (D8): none of the rebuild reasons that D4 lists, including no audit position and a side table generation that differs from the checkpoint's. A recorded position ahead of the head, and a suffix row with no path, on which the follow withdraws (`media_bindings.py:535-537`, `:543-545`), are rebuild reasons here too.
3. It reads the audit suffix from the cursor to the snapshot's head. A suffix of more than 1,536 rows gets the busy answer below before the body, and admits as unknown after it.
4. It derives the suffix's pages from the snapshot with `prepare_delta` and the per-page rule, as the follow does before it publishes (`media_bindings.py:546-550`). `prepare_delta`'s lookup of the companions of changed binaries runs in the step 1 transaction, so it sees the rows at the cursor.
5. It corrects the D1 read for those pages. For each version that a touched page's published rows or derived rows name, one indexed lookup over the binding rows and the side table's counted rows gives the version's figure with the published rows and with the derived ones. The total is the D1 total, minus the published figures of those versions, plus their derived figures. The conflict count is corrected the same way, and the derived unknown rows replace the touched pages' unknown rows.

`prepare_delta` and the per-page rule write nothing. `prepare_delta` opens the media ledger read-only (`media_bindings.py:497-498`), takes each body from the snapshot's images or reads it (`:508-516`), and returns a value (`:519`). In store mode that read comes from the snapshot for every page that the store owns (D3), and from disk only for a page that it does not own. `from_page` parses the page, reads Trash placements (`trash_metadata.py:403-418`, `:482-487`) and inspects pooled files (`media_bindings.py:231-235`), and returns a value. The follow writes only in its publication, under the guard (`media_bindings.py:554-566`), and in its two withdraws (`:536`, `:544`). Upload admission stops before both.

An upload that does not fit is refused with `MEDIA_ALLOWANCE_EXCEEDED`, as a confirmed census refuses it today (`media_store.py:1676-1678`). Only a genuine unknown admits it, as an unknown figure does today (`media_store.py:1679-1681`): a projection that fails step 2, a recorded failed rebuild, a standing follow stall, an unknown row or a conflict after step 5, or a read error. Upload admission catches today's set (`OSError`, `ValueError`, `TypeError`, `MediaStoreError`, `HeldFsError`) and the D3 tuple of race and read-failure classes, which adds `sqlite3.Error`, `RecursionError`, `CollectionStoreError`, `CollectionStoreUnavailable` and `ReservedPathLeafError`. On any of them it admits. A race that step 4 meets, such as `PlacementChanged` or a placement that disagrees with the snapshot, therefore admits the upload as unknown and never fails the request. It starts no rebuild. Offload checks again before it publishes. In file mode, upload admission keeps today's census path (D1).

**Why lag refuses or answers busy while a needed rebuild admits.** On lag the exact total at the head is computable within the admission budget, so admission decides exactly: refusing an upload that cannot fit saves the owner local bytes that offload would refuse later. Past 1,536 rows that computation would break the 1 s budget. Before the body arrives, admission answers busy until a follow shortens the suffix, and the client still holds its bytes and its link. After the body has arrived, a busy answer would make the client send the file again, on a new link for a ticket, so admission admits as unknown and offload checks before it publishes. When the projection needs a rebuild or a stall stands, no bounded exact answer exists, so admission admits as unknown, as it admits on an unknown figure today, and offload checks before it publishes.

**Busy before the body, unknown after it.** Past 1,536 rows, upload admission answers `MEDIA_STORE_BUSY` only at the two checks that run before the body arrives: the ticket upload before its form (`server_transfer.py:923-926`, which moves into `_ticket_admission`) and the resumable session (`:1689-1690`). Each returns it as HTTP 503 with a `Retry-After` header, where it returns a refusal as 413 today. The resumable session answers busy with `_tus_refusal(..., 503)` and the header, as it answers its other busy codes (`:1709`, `:1739`). The ticket upload after its form (`:945-946`) and the form upload (`:1368-1369`) check after the body has arrived, so they admit the upload as unknown. Each check states which kind it is (`upload_refusal`'s `before_body`). The busy answer is a result, not an error, so the catch above never turns it into an admission. In both cases upload admission also wakes the watcher's reconcile thread, through the watcher registry (`file_watcher.py:204-205`), to follow the trail to the head as `recover` does (D4), without moving the next sweep. That woken pass only follows: it retries no failed rebuild and starts no rebuild, which stay with the store sweep (D4). Wakes that arrive while a pass is due or running join that pass. `Retry-After` is the pass's expected time, one replay budget of 0.5 s per publication batch (Cost), at least 1 s and at most the reconcile interval. When no watcher runs for the vault, `Retry-After` is the reconcile interval.

**A ticket upload keeps its link where it can.** `claim_upload` consumes a ticket before the body arrives (`upload_handoff.py:435-441`), and `_receive_ticket_upload` adds the spent-link remedy to every answer but 201 (`server_transfer.py:888-894`). So a 503 after the claim would point to a retry with a link that no longer works. The hook signals a busy answer or a refusal with an exception that does not subclass `ValueError`, because both ticket routes answer a `ValueError` from `claim_upload` as an unusable ticket (`server_transfer.py:1106-1108`, `:1286-1289`); the resumable hook already uses `SessionError` (`upload_sessions.py:129`). The before-body check can run before the claim. It needs only the `Content-Length` header and the ticket's lane, and `claim_upload` has validated the ticket's record before it deletes it. So `claim_upload` runs its admission hook for a non-resumable ticket too, with the ticket's lane, after its checks and before the delete (`upload_handoff.py:435-437`), as it already does for a resumable one (`:432-434`). Both ticket routes (`server_transfer.py:1107`, `:1287`) pass the before-body check as that hook, and answer it before the claim, as the read-only answer is (`:1102-1104`). A busy answer there leaves the ticket usable, and so does a refusal there, as on the resumable route; neither names a spent link. The after-form check (`:945-946`) needs the file's name, which arrives in the body, so it runs after the claim. It never answers busy (above), so no answer after the claim asks for a retry with a spent link. No ticket is restored, and no request thread waits for the follow.

**Concurrent checks share one derivation.** Checks that run at the same time at one audit head, with the same checkpoint, side table generation, policy and store file, share one derivation of the suffix (`_shared_suffix`). The first check derives, and the others wait for its result or its error. Each check still reads its own total and corrects it in its own ledger read. **Known limit:** checks at different heads, or one after another, each derive their own suffix, up to the 1,536-row bound each.

### D6. A rebuild publishes at its snapshot's audit position

A rebuild holds one store snapshot through the page walk, the retirement check and the lost-binding check. The existing follow replays later saves from that position. Build the replacement bindings, policy filings, side rows and running total outside the mutation boundary.

**Why a staged swap.** The media ledger has one SQLite writer slot, and several actors wait for it while they hold the vault boundary: offload's publication on the store thread that commits saves, the protection hold, eviction, hydration, prune and the drain. A rebuild that wrote its whole diff in one transaction would hold that slot for the whole write, so those actors, and the saves behind them, would wait for it. That write grows with the number of bindings, so at the load target it would hold the slot far longer than one staging batch, and past the ledger's 5 s busy timeout those writers fail. The staged swap holds the writer slot only for bounded staging batches, which yield between them, and for a publication that checks and renames tables. Task 3.4 checks that publication against the budget.

Task 3.4 also compared a one-transaction rebuild with the staged swap, on the same projection at the load target, with writers contending for the ledger. The one-transaction shape holds the writer slot for its whole write, so a rebuild that writes most rows can keep a contending writer past the ledger's busy timeout. The swap's batches yield between them, so contending writers wait more often but for less time.

A third shape writes the rebuild into the live tables in bounded batches, under a checkpoint marked incomplete, with eviction paused until it ends. It drops the staging tables, the journals and their triggers, the swapped index names and the `*_former` tables. It also drops most of task 3.16's qualification: stops during staging and publication, the foreign keys after the renames, and the receipts copied into the staged witness table. Its cost is the live projection for the whole rebuild. Today the live projection stays published and usable while the swap stages: `_rebuild_store` withdraws it only when the rebuild fails, follows keep publishing to it, and the rebuild still publishes at its snapshot's audit position when only follows moved the checkpoint. Most store-mode rebuilds already run while the allowance cannot be used, because `recover` rebuilds only when the cursor check fails (D4). The drain census does not: it rebuilds while the projection is current, at most once an hour (D4). In place, each such rebuild would stop offload, upload admission and eviction for its whole length. The rebuild also coalesces the media cache, which eviction, prune and the drain read, so in place they would read a half-coalesced cache between batches. So the swap stays.

The rollback floor does not come from the swap. Commit `871fb616` added the filing receipts, and every rebuild shape calls the coalescer that keeps them, so any shape needs that floor. The swap adds only the swap-specific part of task 3.16.

The swap costs the staging tables, a cache journal with its triggers, the reserved index names and the rollback proof of task 3.16. Each staged table takes its live table's shape from one definition in code (`_create_projection_tables` for the projection's tables, `MEDIA_CACHE_COLUMNS` for the cache), so a column added to a live table reaches its staged twin. A test checks that every staged table matches its live table, also on a ledger upgraded from the first cache columns.

1. Claim one staging slot under a process-owned rebuild lock. Use fixed table names for each slot.
2. Fill the staging tables in bounded SQLite transactions. The staging tables have the same columns, constraints and equivalent indexes as the live tables. Their index names must remain distinct from the live and retired indexes.
3. Prepare the replacement cache from one pinned ledger read. Coalesce against the staged bindings. Keep read times and keep byte identities at the paths they prove. Stage the exact filing receipts in the receipt table that the rollback release reads. Copy each existing receipt and retain a trusted cache receipt that the coalescer moves to a physical key. A filing receipt contributes no bytes to physical occupancy. Check that the staged cache and receipts give the same positive and negative proof as the census.
4. Catch up cache and receipt changes outside the boundary. Install both journals before the census reads the live cache. Record the old and new cache keys, and record new receipts by exact filing, reference and digest. A dirty cache path covers its original and candidate physical keys. Refresh those groups and acknowledge each group only if its dirty revision still matches. If an exact receipt changes the answer for a displaced filing, build again. An unrelated job write or a read-time update leaves the census current.
5. Take writer authority for a single SQLite transaction; in store mode the publication takes no vault boundary. Try for the write slot without waiting. Check that only follow rounds moved the projection checkpoint since the start, then check the policy, store audit row and staging owner. Publish only when both journals are empty. Otherwise end the transaction and catch up. Rename the live and staged tables, remove both journals, and record the checkpoint, audit identity, side generation and running total in that transaction. The checkpoint keeps the snapshot's audit position and takes the generation after the live one, so the next follow replays the saves after the snapshot.
6. Reclaim the retired rows outside the boundary in bounded transactions. Keep the original index names on empty tables reserved for the prior initializer. Drop the other retired tables only after they are empty. Recover an interrupted build through the same staging slot after its owner lock becomes available. It never takes data from a half-built stage as published data.

Follow stops advancing a projection with an invalid side generation. Where a configured allowance needs a total, follow also stops for a missing or stale total stamp. New saves still append audit rows. Keep the published tables readable, but report that the allowance is being counted. The rebuild can publish at its snapshot's audit position and replay the suffix. Recheck the collected placement witnesses outside the boundary just before attempting publication.

Pin each multi-statement ledger read that checks a checkpoint and then reads its bindings, policy filings, cache occupancy or eviction candidates. An existing transaction supplies the snapshot when the caller already holds one. The final mutation still rechecks custody.

Each receipt already in the live receipt table survives a cache row update or deletion. A receipt from a staged cache move stays provisional until the swap. Refresh a dirty cache key's provisional receipts with its physical rows, and discard any superseded provisional receipt unless the live receipt table proves it. This also covers canonical filings that move after the census.

The initializer must recognize the equivalent indexes on the published tables. Keep the legacy index names reserved across successive swaps so the rollback package never rebuilds indexes on its first job open. Keep the existing table shapes for its positional inserts. Verify its lookup, occupancy, retained-byte status and repeated drain after cleanup and through the next swap. An older inventory row alone supplies no filing receipt. If an earlier release already erased that receipt, the moved filing stays unresolved. Qualify the released rollback package before shipping the rebuild.

SQLite applies a rename to schema text and keeps indexes attached to their table. It also updates the foreign key from the policy filings to their bindings. All tables that switch together live in the same SQLite database, so a reader sees one complete publication. SQLite WAL has one writer. A staging batch must release that slot between transactions and yield when interactive writers have queued. Turn off the automatic WAL checkpoint on the guarded publication connection. Normal ledger writes and connection close retain their checkpoint behaviour outside that hold. Run the catch-up for a bounded number of batches per pass. If writers keep the cache dirty, keep serving the existing projection and retry outside the mutation boundary. A cache row that records only a new read time must not restart the vault census.

Use a SQLite build with the WAL-reset fix for concurrent and crash proof. Check the exact build, since a vendor can backport the fix. Keep SQLite 3.45 as the compatibility and timing reference, and record both runtimes. Time commit, checkpoint, foreground saves and reads through staging and reclamation. Record WAL growth with a pinned reader. Preserve the ledger's current power-loss contract under `synchronous=NORMAL`. A loss may roll back a cache or projection transaction as a whole. The next sweep verifies the checkpoint and repairs derived state from its sources.

The storage design uses [SQLite ALTER TABLE](https://sqlite.org/lang_altertable.html) and [Write-Ahead Logging](https://sqlite.org/wal.html). The local proof follows the trace-to-regression method. It must time SQLite's writer and the service boundary separately and exercise the races that invalidated the earlier proof.

### D7. The custody seam withdraws only for a displaced page

`repair_paths` (`media_bindings.py:725`) catches the errors that its own derivation raises and returns, instead of raising out of the custody seam:

- **A displaced page:** the trail cannot express the change as binding rows, so the seam withdraws the projection. The rebuild that follows records the page (D3).
- **A page with a deterministic fault (D3), such as one that binds an original and does not parse:** the delta deletes the page's binding rows and writes its unknown row with the eviction flag set. The seam withdraws nothing.
- **A race or a transient read failure, of the classes that D3 lists, such as a Trash placement that changed or a store read error:** the seam withdraws nothing and records only a follow's stall count (D4). The projection lags and is not current, and the next follow replays the rows (D2, D4).

Today such an error leaves the custody seam, and a seam that raises makes `apply_receipt_paths` invalidate the scope of every seam (`freshness.py:2497-2523`).

**The seam's invalidation does nothing in store mode.** The custody seam registers `invalidate_scope` as `media_bindings.external_change` (`media_store.py:80`), which withdraws the projection with no check of the mode (`media_bindings.py:718-722`). Freshness calls every seam's `invalidate_scope` when another seam fails to apply or verifies stale (`freshness.py:2497-2523`), on a custody audit mismatch (`:2558-2561`) and on reconcile drift (`:1815`). So today an unrelated save can withdraw a complete projection in store mode and force a rebuild. In store mode, `external_change` returns at once, as `operation` (`media_bindings.py:427-431`) and `begin_file_change` (`:456-457`) already skip store mode: the trail and the identity check prove the projection exact (D8). A failed publication does not reach the projection in store mode. The finalizer that records one, `_publication_intent_finalized` (`file_watcher.py:1480-1493`), runs only for an intent that the watcher holds. A watcher with the store importer holds none: each observation sits behind the importer's early return (`:1431-1432`, `:1656-1657`). If the finalizer did run, `_record_external_locked` would call `external_change` (`:1459`), which now does nothing, and set a path mark (`:1474-1477`), which the projection does not read in store mode (D8). So it needs no fix. In file mode, `external_change` keeps today's withdraw. An error in this optional projection should cost only the projection.

### D8. The audit head is the store frontier

In store mode, `current()` compares the projection's recorded audit position with the store's audit head. It no longer compares the store revision, and it no longer reads the pending-outside mark (below). Its frontier test holds only what the projection owns: the projection is complete, records the current policy and records the audit head as its position, and the audit row at that position is the one that it followed (below). Each caller adds what it needs:

| Caller | What it requires |
|---|---|
| `recover` (`media_bindings.py:937`) | The frontier test without the head, the side table's generation, an identity record and, when an allowance is configured, a matching total stamp (D4). Follow ordinary lag |
| Offload's allowance checks, before and under the holds (D2) | The frontier test, the side table's generation and a matching total stamp. An unknown row makes the total unknown (D5) |
| Eviction (`media_store.py:3693`, `:3969`) | The frontier test and no flagged unknown row (D3) |
| Status and eviction candidates, through `_cache_selection` (`media_store.py:4034`) and `_occupancy_paths` (`:4056`) | As eviction |
| The retained-store drain (`media_store.py:4786`, `:4803`) | As eviction |
| The offload scan, through `unreferenced` (`media_bindings.py:964`) | As eviction |
| Protection, through `_policy_ready` (`media_bindings.py:992`) | As eviction |
| Upload admission (D5) | The frontier test without the head, the side table's generation, an identity record and a matching total stamp, at the cursor. Apply a suffix of up to 1,536 rows in memory. An unknown row makes the total unknown |

Every caller of the eviction kind stops on a flagged row where it stops today after a failed rebuild. Status counts pooled bytes as not reclaimable, as its queries do while the projection is not current (`media_store.py:4026-4027`). The offload scan walks every companion instead (`media_store.py:1315-1318`). Protection keeps today's stop: a failed rebuild today leaves the projection incomplete, so `_policy_ready` is false and protection planning reads no policy keys (`media_bindings.py:1001`, `:1025`). A flagged row keeps it false.

**The pending-outside mark.** In store mode, the watcher hands an outside edit of a store page to the importer and returns before it marks anything (`file_watcher.py:1635-1636`, `:1656-1657`). So the audit trail, not the mark, names that edit. The marks left in store mode fence the access policy (`file_watcher.py:1637-1647`) and derived indexes, such as a failed graph recovery (`file_watcher.py:2221-2223`). None of them changes a page body or the media configuration, so the projection need not wait on them. Waiting would also stall it: in store mode only the access-policy reconcile clears the mark (`file_watcher.py:1824-1830`, `:2198`), because the store sweep returns before the reconcile that retries it (`file_watcher.py:1916-1917`). In file mode, every caller keeps today's check of the mark.

The frontier comparison replaces the revision in three places:

- the follow's check at the head (`media_bindings.py:538-539`), which then returns true without recording;
- the follow's check before it publishes (`media_bindings.py:555`), which requires the checkpoint and the policy that it read, and that the audit row at the position it publishes is still the same row;
- the rebuild's race check (`media_bindings.py:831`), which requires the checkpoint that it started from or one that only follow rounds moved, the policy that it started from, and that its snapshot's audit row is still the same row. A follow keeps the checkpoint complete under the same policy and moves its audit position forward. A withdrawal, a policy change, another rebuild and a sweep's check that changed its rows each end the rebuild without publishing.

In the last two, the head may have moved: the follow replays the rows after the published position (D6).

**Each follow round publishes in one ledger transaction.** Today a round publishes in two: `withdraw` (`media_bindings.py:560`), then `apply_delta` (`:563`, `:366-382`). A reader between them sees an incomplete projection: upload admission would admit an upload that does not fit, and `recover` would start a rebuild that its race check then discards. In store mode, a round instead writes the rows and side rows of its pages, the checkpoint, the identity record and the side table's generation in one `BEGIN IMMEDIATE` transaction under writer authority, with no separate withdraw. It checks the checkpoint and the identity inside that transaction. A transaction that fails leaves the old complete checkpoint and its rows, which the frontier test reads as lag. Every reader therefore sees the old projection or the new one. Offload's D1 read, its checks under the holds and upload admission read the checkpoint and the rows in one read transaction (D1), so they agree on any one publication. `recover` and eviction read a checkpoint that stays complete through a publication, so a round in flight never looks to them like a withdrawal. The follow's withdraws for a restore and for a row with no path (`:536`, `:544`) stay, because there the projection must become not current. In file mode, `operation` and `begin_file_change` keep withdraw then apply, because the withdraw must land before the canonical install.

The follow still withdraws when the recorded revision or audit position is ahead of the store's (`media_bindings.py:535-537`), as a restore of an older database shows.

**Store-mode projection writes take no vault boundary.** The follow round, the rebuild's publication and the sweep's check of pages that the store does not own publish under writer authority and the ledger's writer slot. They hold no vault boundary and leave the canonical commit generation unchanged, so a save never waits for them and its captured validation stays current. Each publication is one ledger transaction that rechecks its inputs inside it. No reader relies on the boundary to exclude a projection write:

- eviction, prune and hydration decide and act inside one ledger transaction, and eviction and prune recheck the checkpoint and `current()` there;
- offload's holds decide on one total read, and the hold already excludes saves, so a follow that publishes during the hold only moves rows from the in-memory suffix into the published total;
- admission, the offload scan, status, upload admission and protection planning already read without the boundary;
- the retained-store drain rechecks the checkpoint, `current()` and the policy in its final transaction.

A publication that reads the policy or the audit row just before a change publishes rows under the old inputs; every reader compares the recorded policy and identity with the live ones, so it reads that projection as not current. Projection writers that already take no boundary (the withdraw, the failure and stall records, the staging slot) show the same. In file mode, `operation` and `begin_file_change` keep the boundary, because they withdraw and apply around canonical installs.

The follow coalesces the changed filings' logical cache keys and their physical cache keys. The starting checkpoint already accounts for the other filings. A replay of one filing has no need to scan every filing that shares its physical key.

**The identity of the followed position.** Each follow and rebuild records the row at its audit position (its `seq`, revision, time and path) and the store file's device and inode. It writes that record with the checkpoint. The follow checks the file at snapshot open and looks up the row by its primary key in the pinned snapshot. A changed file, a different row or a missing identity withdraws the projection. The record holds no SQLite schema cookie: the collection store runs DDL in the same database during normal work, such as an index build, and each one would withdraw the projection. `current()` and upload admission use the same identity check. A separate meta key keeps the existing checkpoint format for the rollback package.

**Why the revision cannot be the frontier.** After each commit's derivation, the derivation drain raises the store revision with no audit row (`vault_store/derivation.py:747-748`). Each commit queues that derivation (`vault_store/write.py:988`). Rederive raises it once per batch (`vault_store/rederive.py:296`). At the audit head, the follow records nothing and returns false unless the revisions are equal (`media_bindings.py:538-539`). So after any save, the projection stays not current until a whole rebuild, and that rebuild publishes nothing when a drain lands during it.

**The invariant.** Every change to a store page's path or body appends an audit row:

- A governed commit writes each page and its audit row in one transaction: `_put_page`, `_delete_page` and `_move_page` (`vault_store/write.py:1280-1367`) each record through `_Trail` (`vault_store/write.py:1237`). `canonical-vault-store` requires one audit row per file in that transaction. The sweep's import commits the same way.
- A migration loads the pages before it turns store mode on (`vault_store/migrate.py:194`). The step that turns it on also records an audit row without a path (`vault_store/migrate.py:807-817`), on which the follow withdraws.
- A rollback empties the pages and records an audit row without a path in the same transaction (`vault_store/rollback.py:460-467`).
- Every other write to `store_pages` changes only `mtime_ns`: `vault_store/projector.py:1172`, `vault_store/migrate.py:801` and the schema step at `collection_store/schema.py:1089`. The projection does not read it. The `store_pages` table of `media_capacity.py:95` is another table, in the media capacity ledger.

Within one store database, the audit position never repeats. `seq` is `AUTOINCREMENT`, triggers refuse to update or delete an audit row, and vault rollback keeps the trail. A database restore can reuse the old position and even produce the same last audit row after a divergent write. A replacement file installed with the service stopped changes its file identity, which requires a rebuild. A restore into the existing file, such as through SQLite's backup API, is caught by the audit row at the recorded position: an older copy either ends before that position, and the follow withdraws, or holds another row there once later commits pass it. The projection reads canonical page paths and bodies and uses the derived ledger for its prior receipts. Task 3.7 proves the SQLite backup case. **Known limit:** a restore into the existing file that reproduces the recorded audit row exactly, its time included, is not detected. This change adds no mechanism for it.

**Existing behaviour that this fixes.** Pooled eviction and the retained-store drain call the same `current()`. In store mode, after each save's derivation, eviction keeps every candidate (`media_store.py:3969`) and does not retire a shared cache proof (`media_store.py:3693`). The drain census refuses (`media_store.py:4786`, `:4803`). This lasts until `recover` rebuilds the whole projection (`media_bindings.py:937-942`), which runs only when an offload scan or a protection pass calls it, and the next save starts it again. Task 3.12 reproduced the stall on the code before this change. The store revision advanced during derivation and the audit position held. The changed code evicted the original without another rebuild.

### D9. A broken page that can name no original is left out, and a count that keeps failing raises an alert

Before this decision, one page whose front matter did not parse made the total unknown and stopped eviction, even a deleted note in Trash that never had an original. Offload then refused every original.

**The rule.** A page whose front matter does not parse is left out of the total and gets no row when three checks all find nothing:

1. **The front matter's own text** holds none of the closed field names that name a stored copy, or describe or bind an original (`originals._NAMING_FIELDS`, which includes every custody field), and no escape (`\x`, `\u`, `\U` or a joined line) with which a quoted key could spell one. A field name anywhere in the front matter counts, also inside a value. The body does not count, because no reader takes a reference from it. Front matter that never closes is the whole text.
2. **The media ledger** records no original whose companion has the page's file name, in any folder. The page may have been moved or deleted after it broke, so a name that Trash changed is also compared without the time, the folders and the number that Trash put into it. A namesake elsewhere keeps the page unknown, which is the safe side.
3. **In store mode, the projection** holds no earlier binding for the page, and no side row that names an original for it, as a displaced page or one that the store does not own has. When a broken page with such a row is gone in the same follow round in which another broken page appears, it was moved or renamed: the new page's row takes over the original's name, so a later rebuild keeps it unknown. A page with the original's own file name takes it first, and another broken page takes only an original that no file name claimed.

Every other page that does not parse stays unknown, and so does a page that cannot be read or decoded, or whose opening fence leaves no certain extent. The census, the file-mode rebuild and delta, and the projection share the first two checks. The ledger is read only when a page does not parse. One read of its file names then serves every such page of a census, rebuild, follow or delta, so many broken pages cost no more reads than one. Its time grows with the originals that the ledger records.

**An export** treats such a page as unread, because `bound_references` still reports it, as a class of its own (`NamesNoOriginal`). So `evicted_members` looks behind it in the ledger, as before.

**Known limit.** A companion whose damage removed every such field leaves the total when the ledger no longer records its original, or when its file was renamed since and no follow round saw that rename by itself. That is always so in file mode. In store mode it is so when the damage and the rename arrive in one round, or when a rebuild runs before the follow reaches the rename, as after a withdrawal or a changed configuration. A page moved in such a way under its old file name stays unknown for as long as check 2 finds its original. An eviction pass drops the ledger's row of an original that has its bytes on the volume and no readable companion. It keeps that row while a broken companion lies beside the original (`_prune`), but not when the companion was moved away, so the total can then become too small. The total is then too small by the bytes of each such original, so a fault that damages and renames many companions adds up. The effect is that offload can store more than the allowance; no stored copy is deleted because of this count. The vault audit names a page whose closed front matter does not parse, but it reads neither Trash nor other excluded folders, and it reads an unclosed one as a plain note. Such a page can therefore leave the total with no sign.

**Known limit of the takeover.** When a broken companion is renamed or erased in the same follow round in which an unrelated broken page is written or moved, that page also takes the original's name. It then stays unknown after its repair, because it looks like a page that lost its binding, until it is deleted or moved. The refusal names it.

**The alert.** While a cell cannot count its media, it keeps its uploaded files on its own volume, and only its own status says so. `cellctl` raises one alert per cell when the count has failed for more than 24 hours and at least two of its backups reported it, with no known count between them. Backups that prove neither, such as one with no record, do not stop the clock. A cell that backs up nightly reports once a day, so a shorter bound would fire on one failed count.

- **What a failure is.** The figure that each backup reports is also empty when nothing was ever counted or a count still runs, and neither is a fault. So the cell marks its record (`media_count_failed`) only when a recorded census has no total, or the ledger cannot be read. An older cell sends no mark, so its failure raises no alert until it is upgraded. An older `cellctl` ignores the mark. **Known limit:** a projection that never becomes current reports a running count for ever, so it raises no alert, although offload waits. The cell's status shows it, and the runbook names it.
- **Where the start is kept.** `custody_observation.media_count_failing` in the cell's row holds the first and the last failed report, written together with the backup's time. `cellctl` loses its memory at each restart, and a new column would need a Substrate migration.
- **How it ends.** A known count drops the record, or marks it as known while the alert may be open, and then only the resolution is sent, also after a restart. When backups stop, the backup-age alert fires instead. When the database refuses the record, the backup is written without it.

## Rejected alternatives

- **Waiting for the trail to name a blocker before a failed rebuild runs again:** dropped, because no remaining blocker can appear in the trail. A fault of a page that the store owns is an unknown row, a snapshot error names no note, a plain binary never touches disk, a placement race settles with no audit row, and a page that the store does not own never appears in the trail (D3).
- **A census over one store snapshot outside the boundary, with the audit suffix since the snapshot replayed under each hold:** no save can invalidate it.

  | | Snapshot census | Binding projection (chosen) |
  |---|---|---|
  | Stored state | None beyond today's census record | The side table, the per-version tables and the running total |
  | Rebuild | None: each batch walks again | The staged swap with its journals and `*_former` tables, and the release gate (D6) |
  | Work per offload batch | A walk of every page outside the boundary, which grows with the vault. Today's batch already walks once per queue drain (`media_worker.py:533-535`), so this moves that walk off the boundary rather than adding one | A follow of the changed pages |
  | Upload refusal | Another walk on the upload path to confirm a refusal | The unread suffix, applied in memory (D5) |
  | Upload past a large backlog | No busy answer | Busy before the body, unknown after it (D5) |
  | Under steady capture | Before each hold the batch rolls its census forward in memory outside the boundary, over the suffix since its snapshot, as upload admission does (D5); it keeps up while derivation outpaces saves. Each roll-forward repeats in memory and is lost when the batch ends | The follow brings the suffix within one batch before each hold and publishes it, so later batches and uploads start from it (D2) |

  Rejected because its walks grow with the vault, on the upload path too, and every batch repeats its roll-forward from its own snapshot.
- **A recorded census, confirmed by a walk only near the allowance:** it needs a margin constant, and it still walks under the boundary near the limit.
- **Lending the boundary between chunks of the walk:** saves still wait for each chunk, and a write in any chunk restarts the census.
- **A covering scan for each owner-total read, in place of the running total and the per-version tables:** simpler.

  | | Covering scan | Running total with per-version tables (chosen) |
  |---|---|---|
  | Stored state | The covering version index only | `media_version_occurrences`, `media_version_figures` and the total stamp |
  | Writes | None beyond the binding rows | Per-version updates in each follow publication, in the sweep's check of pages the store does not own and in rebuild staging. Each runs inside a writer hold that the 0.5 s follow budget bounds |
  | Read under each of an offload member's two holds (0.5 s each) | A scan of the whole index, which grows with the vault | One stamped read, plus one seek per version that the suffix touches |
  | Read per upload check (1 s); a Source ticket checks twice | The same scan, plus the suffix correction | One stamped read, plus the suffix correction |
  | Reads outside the boundary: admission, the reuse figure, the offload scan and status | The same scan each | One stamped read each |

  Rejected because its read under each hold grows with the vault, while the hold budgets do not; the per-version tables keep that read constant at the cost of their writes.
- **A second projection of every page's reference:** it repeats the binding projection's rows and deltas. The side table holds only the pages that the binding rows cannot.
- **Raising in `from_page` for a reference without a binding:** simpler, but it stops eviction and the retained-store drain on a page that blocks only the allowance.
- **Recording the new revision when the follow finds no new audit row:** it keeps the revision in the comparison, which the store does not guarantee to move only with pages. The audit head is the frontier that the store's own contract guarantees (D8).
- **Waking the follow after each store commit:** it keeps the unread suffix near empty, so uploads derive less and rarely get the busy answer. But each woken pass that finds rows is a follow round, which holds the media ledger's writer slot to publish, so such holds grow with the commit rate. Offload's publication on the store thread, eviction and hydration wait for that slot while they hold the vault boundary (D6). Upload admission already corrects the suffix in memory, so the follow keeps its sweep, pre-hold and upload triggers.
- **A projection in file mode too:** it needs a withdraw at each start and a rebuild that races companion writes, for a mode that is being retired.

## Correctness against concurrent writes and erasures

Each store-mode change that can add or remove a stored reference reaches the projection as follows:

- **A governed write of a page the store owns** records an audit row per path (`vault_store/write.py:1237`). The follow reads every Markdown path of the batch from the pinned snapshot (`media_bindings.py:546-549`) and applies the binding rows and the per-page rule. This covers:
  - offload publication and reference confirmation, which replace `ReferenceUsage.charge`;
  - a copy again of a damaged pointer, which replaces the `pointer_replacements` marker;
  - releases, Trash moves, recovery and emptying Trash;
  - moves and renames;
  - companion rewrites by extraction, governance and backfill;
  - an owner's edit through the write tools, including a malformed reference or one without a binding.
- **Writes in `_trash`, `_archive`, `_attachments` and `_Adoption`.** The store owns these folders (`vault_store/ownership.py:94`), so their writes are in the trail. The follow does not depend on custody calling the seam for such a path, which the index's excluded-folder rule can skip (`index_sync.py:1984`). The audit head check (D8) makes the projection not current until a follow, and offload's own follow (D2) replays the row.
- **An outside edit of an owned file, an edit made while the service was stopped, and a restore of the vault's files.** The store sweep imports each as an audit row (`file_watcher.py:2044-2058`).
- **A migration and a rollback** record an audit row without a path (`vault_store/migrate.py:814`, `vault_store/rollback.py:464`). The follow withdraws on it (`media_bindings.py:543-545`). A projection that the vault kept in file mode, as a pooled vault does, has no audit position, so the follow never reads that row. `recover` rebuilds it, because it is not current (D4).
- **A restore of the store's database.** The follow withdraws when the store's revision or audit head is behind the checkpoint (`media_bindings.py:535-537`), or when the row at the recorded position is another row (D8).
- **A derivation drain and a rederive** raise the store revision and change no page's path or body (D8), so the projection stays current.
- **Pages the store does not own** follow D3.
- **A configuration change** changes the policy key (`media_bindings.py:200-210`). The follow leaves such a projection alone (`media_bindings.py:531-532`), so it stays not current, and the next `recover` rebuilds it (D4).
- **Erasures.** Deletion, emptying Trash, `forget_original` and the release paths of offload and eviction are governed writes. Their delta removes rows, and the total falls. A total read before an erasure is higher than the truth, so at worst it refuses. The check under the hold reads the lower total.

Each follow publication is one ledger transaction, and each check reads the checkpoint and the total in one read transaction, so a check never sees half a delta. A write between two checks moves the checkpoint, and the second check reads the total again.

`add-cloud-media-store` accepted a gap: an owner's own edit that binds a version no other companion names was under-counted until the batch ended. In store mode that gap closes for an edit through the write tools, which is counted before the next hold. A disk edit by an outside editor is counted after the next store sweep.

## Cost

**Per offload member, outside the boundary:**

- the follow rounds of D2, each a store snapshot read of up to 32 audit rows and their pages' bodies, a parse per page, and one ledger transaction under writer authority, with no vault boundary;
- one ledger read: the checkpoint, its running total, up to 8 reuse candidates and up to 5 named blockers.

**Per member, under each of the two holds:**

- reads of the checkpoint, the store's audit head, the audit row at the recorded position and the mode, which cost the same at any size;
- one running total read when the checkpoint moved;
- a read-only correction from at most 256 audit rows when the projection lags: one body parse per changed page and indexed lookups per touched version, with no ledger write. When a changed page is broken and names no original, it also reads the ledger's file names once (D9).

No note is walked for the allowance. Today each hold can include a walk of every note's header.

**Per save, in store mode.** A save's own request takes no allowance hold and does no projection work, and no projection write holds the vault boundary (D8). The projection follows the audit trail in the background: on the store sweep at each reconcile interval, before each offload hold (D2), and in the follow-only pass that a busy upload wakes (D5). Each follow round reads its rows' pages from a pinned snapshot and holds only the media ledger's writer slot to publish, for at most 32 rows. A media writer that holds the boundary, such as offload's publication on the store thread, can wait for that slot for at most one round. A store-mode operation that still calls the custody seam pays one such round.

**Per upload admission in store mode:** one ledger read transaction, with the D1 read and one indexed lookup per touched version, and one store snapshot read of the audit suffix and its pages' bodies, with a parse per page. It takes no boundary and writes nothing. Between follows the suffix grows with every save, so an upload during a burst of saves can read up to 1,536 rows. Past that, a check before the body gets the busy answer, a check after it admits as unknown, and both wake a follow. Concurrent checks at one head share one derivation (D5). Today an upload reads the recorded census, and walks every note under the consistency guard when that record says the upload does not fit (`media_store.py:1671-1678`).

**Left-out pages:** the store sweep runs the walk outside the mutation boundary. It lists each directory under the managed root and reads the header of each page that the store does not own.

**Rebuild:** one streaming read of the store's pages and the left-out pages, outside the boundary. Staging also reads the cache and constructs an equivalent set of indexed tables. During the build, cache writes record the affected paths in the media ledger. The publication holds the boundary only for the checks and the table renames. Measure that hold with the service's lock events. In store mode a rebuild runs on the watcher's reconcile thread, outside the startup sequence (D4). Staging's and reclaim's SQLite writer holds are bounded by rows, not by time, and have no budget. **Known limits of a rebuild in store mode:**

- It runs on the reconcile thread, which also imports outside edits, so those imports wait until it ends (D4).
- Each rewrite of a displaced companion withdraws the projection, so each such rewrite costs a full rebuild (D3).
- Its staging and reclaim batches are bounded by rows, not by time (below).

Most batches hold the writer slot briefly, but a batch that stalls on disk can hold it far longer. Another ledger writer, such as hydration, waits for the slot with SQLite's busy handler, whose growing sleeps can miss the short gaps between back-to-back batches. **Known limit:** during a rebuild, such a writer can wait well beyond one batch, up to the ledger's 5 s busy timeout, after which it fails and retries as it does today. Rebuilds are rare (after an upgrade, a configuration change that reaches the bindings, a migration or a failure), and a follow-up can pace the batches after a long hold if the installed service shows such waits.

**Budgets:**

| Measure | Budget | Fallback if missed |
|---|---|---|
| Owner-total read at 100,000 bindings on a generated ledger, on SQLite 3.45 | p95 ≤ 100 ms | None needed: the running total (D1) is built, and the covering scan stays as the independent check |
| Each follow round's ledger writer hold | p99 ≤ 0.5 s | Reduce the write batch while preserving the read-only correction and admission bounds |
| Rebuild publication's ledger writer hold at 100,000 bindings | p99 ≤ 0.5 s, from at least 20 publications | None left: the staged publication (D6) is built |
| Upload admission with a suffix of 1,536 audit rows, at 100,000 bindings | p95 ≤ 1 s | A smaller suffix bound, past which the upload gets the busy answer |
| Allowance holds on a save's request path in store mode | None | Move the work off the request path |
| Follow publication writer holds while four writers save | p99 ≤ 0.5 s | Reduce the write batch |

The 0.5 s bound is the Records bound for one boundary hold by import work (`openspec/specs/records/spec.md:790`). It applies here to the ledger writer slot, because actors that hold the boundary wait for that slot. Task 3.4 measures on one named reference machine with SQLite 3.45. A run on a machine under other load is not evidence for a budget, and every p99 comes from at least 20 samples. Task 3.5 also reports the paired served save latency with and without an allowance, with its 95% interval, as evidence of no detectable change, not as a budget. The before-and-after that shows the gain is a save that lands during an offload's allowance check, timed on the code before this change and after it, on the same machine at the load target (task 3.5).

The covering query scans versions in index order. It serves as an independent check for D1. Verify the staged rebuild and running total under concurrent service writes. Keep measured timings and runtime details in private evidence.

## Failure modes and who pays

| Failure | What happens | Who pays |
|---|---|---|
| Projection not current, such as after a migration, a broken trail, a displaced page or a configuration change | Offload waits, the job returns with its attempt refunded, status says the total is being counted. Upload admission admits as unknown, and offload checks again before it publishes | The owner: originals stay local until the rebuild, so volume use stays higher |
| The projection lags by more than 1,536 rows at an upload | Before the body: `MEDIA_STORE_BUSY` as HTTP 503 with `Retry-After`. After the body: the upload is admitted as unknown. Either way a follow-only pass wakes (D5) | Before the body, the uploader, who retries after the hint. After it, the owner's volume until offload checks |
| The follow cannot catch up before a hold | `MEDIA_STORE_BUSY` with the queue's backoff | The owner's volume, while the vault writes faster than 2,048 rows per member |
| A rebuild fails as a whole | `MEDIA_ALLOWANCE_UNKNOWN`, with up to five notes or files named. The rebuild runs again at the next sweep, after a generation move, or once after start | The owner, while the source stays unreadable |
| A follow cannot advance on a race that persists, such as a Trash rename that the projector still owes | The follow lags and logs the cause at each pass. Until the stall stands, offload waits and uploads decide on the suffix, or past the bound get the busy answer before their body (D5). After 3 passes and 10 minutes the stall stands (D4): the total is unknown and names the file, offload refuses with `MEDIA_ALLOWANCE_UNKNOWN`, and uploads admit as unknown. It clears when a follow passes the row | The owner's volume while the stall stands, and the owner, who repairs the named file if it does not settle |
| A placement on disk disagrees with the snapshot, as after a Trash move whose rename the projector still owes | A follow lags and logs the placement's path. A rebuild fails as a whole, names the placement and runs again at the next sweep (D3) | Offload waits until the projector moves the file |
| A note that the projection cannot count, including the stricter cases (D3) | The projection publishes, and the total is unknown and names the note. Eviction stops where it stops today | The owner repairs the note, and the fix's delta clears it |
| A page the store does not own changes between two sweeps | An offload can pass the allowance by the versions that the page binds. Upload admission can likewise admit an upload that those versions would refuse, until the next sweep counts the page. Today the upload's confirming census reads such a page from disk | The operator's storage, bounded by that page, for one interval |
| Such a page keeps changing during the sweep's walk | The check keeps the projection and runs again at the next sweep | The operator's storage, for one more interval |
| A displaced version whose ledger confirmation changed | Stays counted until the next rebuild, which then names the page | The owner is refused early |
| The custody seam meets a displaced page | The projection is withdrawn, and other seams keep their scope (D7) | The owner waits for the rebuild |
| The custody seam meets a page with a deterministic fault (D3), such as one that binds an original and does not parse | The page gets a flagged unknown row, and eviction stops as today (D7) | The owner repairs the page, and the fix's delta clears it |
| The custody seam meets a transient read failure | The projection lags, and the next follow replays the rows (D7) | Offload waits until that follow |
| A follow's publication fails once, such as on a `ValueError` from the cache coalescer | The round rolls back and the projection lags (D7). Offload returns the job as a wait | Offload waits |
| The media count of a cell fails for more than a day | One alert names the cell (D9) | The operator, who finds the named pages in the cell's media status |
| A page whose front matter is nested too deeply to read | As a page that does not parse: no row when it can name no original, else a flagged unknown row (D9) | The owner repairs the page |
| No store sweep runs, because the watcher is disabled or fails to build | The projection never builds. Offload waits and uploads admit as unknown, and status reports the total as being counted (D4) | The owner's volume, until the watcher runs |
| A follow's publication fails at the same row until the stall stands | The total is unknown and the refusal names the media ledger and its reason, not the round's pages (D4) | The owner's volume; the cause is a fault to report, not a note to repair |
| Unreadable ledger | Total unknown | As today |

**Instrument for waiting.** Offload logs `media_offload_wait` at every `MEDIA_STORE_BUSY` return that this change adds, and once more at the job's publication or refusal. Each event carries the seconds since the job's first such return, the number of returns, the reason for the return and the outcome. The job row stores the time of the first return, so the age survives a restart of the media worker or the service. Publication or refusal clears it. When an installed service shows a wait above one hour, a follow-up finds which withdrawal kept the projection from being current.

## Migration and rollback

- No canonical note changes. Every change below is in the media ledger.
  - `media_bindings.initialize` adds, with `CREATE ... IF NOT EXISTS`: the side table `media_reference_rows` and its indexes, the covering version index and the `(sha256, size)` index on `media_bindings`, and the per-version tables `media_version_occurrences` and `media_version_figures`.
  - The code writes six meta keys as it needs them: the side table's generation, the identity of the last followed audit row (D8), the last failed rebuild (D4), the running total (D1), the staging slot (D6) and a stalled follow (D4).
  - The job table gains `offload_wait_since` and `offload_waits`, added as its other columns are. Every job insert names its columns, so the old code ignores them.
  - A store rebuild creates seven `*_staged` tables, a cache journal table and triggers on `media_cache` and `media_cache_witnesses` while it runs, and removes the journal and triggers at publication. The publication renames each staged table over its live one, so the live indexes then carry names that end in `_staged_<generation>_*`. Four empty `*_former` tables keep the original index names of `media_bindings`, `media_reference_rows`, `media_cache` and `media_version_figures`, so an older package's initializer finds them and builds no index.
- On the first start after the upgrade, a vault in store mode with only an allowance has no complete projection. The first store sweep's `recover` rebuilds it from the store on the watcher's reconcile thread, outside the boundary and after the seed is published. Offload waits until the rebuild publishes. A vault that already tracks bindings has no side-table generation yet, so its allowance waits for one rebuild. Its first follow finds no identity record and withdraws the projection (D8), so its eviction also waits for that one rebuild.
- A vault that migrates from file mode to store mode records an audit row without a path. A projection that follows the trail withdraws on it. A projection that the vault kept in file mode, as a pooled vault does, has no audit position, so the follow leaves it alone, and `recover` rebuilds it because it is not current. A vault that rolls back to file mode uses the census again.
- In store mode `media_owner_census` is no longer written or read. The table stays, because file mode and a downgrade read it.
- A completed swap preserves canonical names, column shapes and foreign keys for the prior package. The prior package can open the ledger, read and write the live cache, and rebuild the live bindings. An interrupted stage and its journal are separate from its published tables. Verify the prior package against both states.
- The running total carries the checkpoint and side generation that it represents. A legacy write that moves the projection makes the stamp stale. On re-upgrade, a current projection without a matching total rebuilds its total outside the mutation boundary before readers use it.
- **Rollback floor:** the first published release that carries the custody repair of commit `871fb616`. It reads the filing receipts in `media_cache_witnesses` that a staged swap carries, and task 3.16 qualifies its exact package against the ledger states above. This change merges only after a release that carries `871fb616` and not this change is published, and task 3.16 passes against that exact package; the pull request names that release. The receipts come from `871fb616` itself, so the floor holds for any release from main after it, not only for this change. A release below the floor does not keep the receipts, so a media note moved after a swap can lose the receipt that resolves its original, as it already can on those releases.
- **Revert:** the old code ignores the new tables and keys and walks again. It maintains the expression index when it writes `media_bindings`. Its status shows the last recorded figure until its first batch census. Its `current()` compares the store revision again, so its eviction stalls after saves as it does before this change.
- **Upgrade after a revert:** either the old code followed the trail without the side table's generation, on a vault that tracks bindings, or it followed nothing, on a vault with only an allowance. In the first case, the side-table generation and the identity record, which the old code does not move, make the projection not current until a rebuild. In the second, the old code never tracked the projection (`media_bindings.py:102-119`, `:933`), so its checkpoint and identity record still match the trail. The projection is not current until it follows to the head, with no rebuild.

## What this supersedes in `add-cloud-media-store`

For store mode only:

- D10, "Complete reference accounting": the owner meter no longer reads the sidecars under the consistency guard. It reads the projection outside it, and the rebuild reads the pages outside the boundary. The rebuild skips the same reserved families, so no second exclusion list exists.
- D10's "it adds no inventory database": the projection is the inventory. Eviction added it, and this change adds a side table to it.
- D10's cache uses the audit trail and the checkpoint as its invalidation contract.
- The 2026-10-30 amendment "One census per batch", its list of writers and the gap accepted on 2026-11-09 are superseded by D2 and the correctness section above.

The code pull request amends the requirement "The media allowance is checked before bytes arrive" in place, with a dated marker. Its batch-census sentence then applies to file mode, and its batch scenario moves to this change. The same pull request adds a pointer to this change to D10 and to tasks 4.5.1 and 5.4.9.
