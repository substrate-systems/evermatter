## Context

The drain and the recall job predate each other's rules. The job asks whether the serving sidecar covers the vault and whether an active pointer names it. In store mode the drain never publishes a pointer, so the job builds again even after the drain has finished.

The drain reads the store, so it never sees an eligible file that the store does not own: a collection's manifest, a note in a dot-folder, or a note outside the managed root when the index covers the whole vault.

## Decisions

**The drain embeds stored pages.** It reads the bytes that the store holds and stamps each page with them, and recall serves only stamped pages. A sidecar that the job built has no stamps, so the drain would compare and stamp it again. The alternative, in which the job builds and the drain waits, needs a second writer of stamps.

**The job embeds the rest, into the same sidecar.** It walks the files at each start, skips by path each one that the store owns, and removes only rows that are not the store's and whose file the walk no longer reaches. A build for another model still encodes every page, because its new sidecar must be whole before the cutover. A change to such a file while the service runs is handled as before this change, and the next start embeds it at the latest.

**The mark needs both builders.** The drain's cursor moves only when a whole first pass ends, so no usable cursor means that the pass is due. The job's state covers its own files: the mark stays while the job starts or after it failed, because the next start retries the pass. With the job switched off nothing would ever embed those files, so they do not keep the mark. Neither read walks the vault.

**A backlog keeps the mark, a few failing pages do not.** A page whose encode fails is owed, and the cursor moves past it. If the encoder fails for much of the vault, the pass ends with most pages missing, so the mark must stay. One damaged page must not mark every answer for good. The limit is what one retry turn takes.

## Risks

- The mark now also shows while the drain compares every page after a change of mode. Those pages were already withheld, so it reports what was true before.
- In quiet mode the drain defers its work, and the job still embeds its files. The mark stays until the owner ends quiet mode.
- Each restart marks recall until the job has walked the files, also when every vector is there.
- A page that the drain parked as too large to prepare has no vectors and does not cause the mark.
- A half-built sidecar from an earlier version stays on disk until a pointer is published.
