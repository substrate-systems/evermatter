# Proposal

## Why

A person can save anything to their memory, and today nothing can take it out again. Deleting a page moves it to Trash and leaves its original file. The one eraser that exists serves service callers. It refuses a store-mode vault, a Source that was never enrolled and a Source that another page cites.

People need to remove what they saved: their own mistakes, and material that someone asks them to take down. Saving whole recordings must wait until that works.

## What Changes

- A new operation `sources.remove` removes one Source that has a memory reference. The agent prepares it. Only the person confirms it, on a page that shows what will go.
- Removal takes the Source's whole correction chain, its copies in Trash, its original file, the further pages of a long text, the frames of a video, its previews, the comments pages that belong to it, and its search rows. A file that another page still uses stays.
- A citation does not block removal. Citing pages and Records rows stay as written. The reply lists the pages and counts the rows.
- The old reference answers "removed on this date". A returning file, a late queued save and a running fetch cannot bring the content back. A deliberate new save can.
- The commit writes one list of what stays. An entry leaves it only when a check finds nothing there. The plan, the page and the reply read this one list, and the reply says "The Source is removed." only when the list is empty.
- A backup never leaves the list. The reply says that nobody checked it, and by when the keep rules would drop it.

## What stays the same

- Ordinary delete keeps moving a page to Trash.
- The service-caller eraser and its contract stay as they are, for file-mode vaults.
- Backups are not rewritten.
- The database files are not cleaned byte by byte. The search index is written again without the Source, but scraps of text can remain in unused parts of the files, and the person reads that before they confirm.

## Scope of the first version

Removal works in an install that meets all of these:

- The person runs Evermatter themselves, as a personal server.
- The vault store is switched on, so the vault is in store mode. A default install keeps its pages in files, and its owner must switch the store on first.
- The server has a web address of its own, because the confirmation page opens there.
- The owner sign-in is set up.

An install that misses one of them answers with the reason and removes nothing. So does a Cloud cell. Cloud needs a gateway that can confirm the person's decision, and that is a separate change. Saving text from video links on Cloud stays off until a cell can remove it.

An imported text can lack a memory reference. Run `maintenance.backfill_ids` before asking for removal. It gives a reference to every page that lacks one.

## Reuse

The delete path of the vault store already removes a page row, queues the file's removal and tells each index. The confirmation page and its single-use link already settle kept saves. The table registries already fail a build that adds an unclassified table. This change adds the removal marker, the check at commit, the original's deletion and the list of places.

## Capabilities

### New Capabilities

- `source-removal`: the person's removal of one saved Source, its proof and its protection against return.

### Modified Capabilities

- `original-replica-custody`: the filesystem store can delete one replica, for a removal only.
- `captured-source-erasure`: a service erases a captured Source in a store-mode vault too.
- `busy-write-intake`: a removal deletes the arguments of a failed save that carries the Source.

The vault store adopts each outside file and holds each outside edit. `source-removal` adds the one exception to that, for a file of a removed Source, as a requirement of its own. So this change waits for no other one.

## Impact

- Code: the store's commit and schema, the importer, the projector, the original pool, the table and sidecar registries, the queued-save replay, link acquisition and the confirmation page.
- Data: two small tables in the store's file for the markers and keys, and two indexes over the pages for the digest of an original. A writer creates them when it opens the store. The store's schema version does not change.
- `erase-captured-source-in-store` is withdrawn unbuilt. This change replaces its store work, and `sources.erase` uses it in a store-mode vault (D9).
