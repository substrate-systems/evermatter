## Context

The drain and the recall job predate each other's rules. The job asks whether the serving sidecar covers the vault and whether an active pointer names it. In store mode the drain never publishes a pointer, so the job builds again even after the drain has finished.

## Decisions

**The drain builds, the job does not.** The drain reads the bytes that the store holds and stamps each page with them, and recall serves only stamped pages. A sidecar that the job built has no stamps, so the drain would compare and stamp it again. The alternative, in which the job builds and the drain waits, needs a second writer of stamps.

**The mark comes from the drain's cursor.** The cursor moves only when a whole first pass ends. "No cursor that the audit trail can follow" therefore means "not every page has been compared", and two indexed reads answer it. Pages that fail to encode stay owed after the pass and are withheld one by one, as before.

**No healing pass before the old sidecar goes.** After a migration from another model, the job runs one pass for writes that landed between the cutover and a stop. In store mode the serving sidecar's own cursor names those writes, and the drain embeds them.

## Risks

- A change of mode now marks recall as warming while the drain compares every page. Those pages were already withheld, so the mark reports what was true before.
- A half-built sidecar from an earlier version stays on disk until a pointer is published. Doctor reports it as left over.
