# Proposal

## Why

A person can save anything to their memory, and today nothing can take it out again. Deleting a page moves it to Trash and leaves its original file. The one eraser that exists serves service callers. It refuses a store-mode vault, a Source that was never enrolled and a Source that another page cites.

People need to remove what they saved: their own mistakes, and material that someone asks them to take down. Saving whole recordings must wait until that works.

## What Changes

- A new operation `sources.remove` removes one Source, whatever saved it. The agent prepares it. Only the person confirms it, on a page that shows what will go.
- Removal takes the Source's whole correction chain, its copies in Trash, its original file, the further pages of a long text, the frames of a video, its previews, the recordings and comments pages that belong to it, and its search rows. A file that another page still uses stays.
- A citation does not block removal. Citing pages stay as written, and the reply lists them.
- The old reference answers "removed on this date". A returning file, a late queued save and a running fetch cannot bring the content back. A deliberate new save can.
- The reply names each place as removed, remaining with an end date, or unknown. Its first sentence always names the copies that are left.

## What stays the same

- Ordinary delete keeps moving a page to Trash.
- The service-caller eraser and its contract stay as they are, for file-mode vaults.
- Backups are not rewritten.
- The database files are not cleaned byte by byte. The search index is written again without the Source, but scraps of text can remain in unused parts of the files, and the person reads that before they confirm.

## Scope of the first version

It serves a personal server in store mode that has an owner sign-in. A file-mode vault and a Cloud cell refuse with a plain reason. Cloud needs a gateway that can confirm the person's decision, and that is a separate change. Saving text from video links on Cloud stays off until a cell can remove it.

## Reuse

The delete path of the vault store already removes a page row, queues the file's removal and tells each index. The confirmation page and its single-use link already settle kept saves. The table registries already fail a build that adds an unclassified table. This change adds the removal marker, the check at commit, the original's deletion and the list of places.

## Capabilities

### New Capabilities

- `source-removal`: the person's removal of one saved Source, its proof and its protection against return.

### Modified Capabilities

- `original-replica-custody`: the filesystem store can delete one replica, for a removal only.
- `captured-source-erasure`: a service erases a captured Source in a store-mode vault too.
- `busy-write-intake`: a removal deletes the arguments of a failed save that carries the Source.

- `canonical-vault-store`: an outside file of a removed Source is not adopted, and a removal stays out of the bar for write holds. This delta is written when `make-vault-store-canonical` has been archived, because it must modify the canonical text. The store code merges after that.

## Impact

- Code: the store's commit and schema, the importer, the projector, the original pool, the table and sidecar registries, the queued-save replay, link acquisition and the confirmation page.
- Data: two small tables in the store's file for the markers and keys, created as needed. The store's schema version does not change.
- `erase-captured-source-in-store` is withdrawn unbuilt. This change replaces its store work, and `sources.erase` uses it in a store-mode vault (D9).
