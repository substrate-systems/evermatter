## Context

Collection inspection resolves declared references by natural key. The link projector resolves row and page links, including members of arrays and objects.

## Decisions

- Discover collections outside the store borrow. Open one read session per stored collection and briefly wait before retrying busy collections at the end.
- Reuse the reference checker and link projector. Batch row key lookups and borrow the published page index. The row check does not parse the page corpus.
- Bound the work per collection by its source rows plus the distinct references across all fields. Bound retained state per field and keep time to report gaps.
- Keep completed field results when a later field reaches a limit. Discard results from a read whose commit moved. Show out-of-scope entries separately from unchecked fields.

## Limits

There is no continuation. A later call starts again, and a collection that always exceeds the bound stays unchecked here. `records.inspect` counts the declared references of one collection, but its limits are smaller than these, so it is no way around them. Two pages that hold one identity open for no read, so a link to that identity leads nowhere here too.
