# Say What a Records Limit Left Out

## Why

Some Records limits cut a reply or refused a call without a way on. A list of drifted item pages and a list of unresolved reference values said only that they were cut. A query on a link field was refused for good after a vault walk that stopped at its cap, although the service could publish the index that answers it. A collection with one file for each row was refused past its file bound without the number or the way to hold more rows, and the move into the collection store refused the same collection.

## What Changes

- Inspection continues its list of drifted item pages: a cut list says how many are left and carries the call for the next ones.
- A cut list of unresolved reference values says how many it left out and names the row query that reads them.
- A flat query whose walk stops at its cap asks for the published link index. It is refused with the retryable `LINK_INDEX_WARMING` while that index is built, and with `LINK_INDEX_INCOMPLETE` only where none can be published. The caps stay, and all callers share one build.
- The refusal of a full file collection names the bound and the move into the collection store. That move reads up to the raw bound which the folder walk already had.

No limit is added, and no reply drops anything that it kept before.

## Impact

- Affected capabilities: `structured-collections`, `collection-row-references`.
- Affected code: `record_governance`, `record_formats`, `semantic_contract`, `query_engine/reference_resolution`, `collection_store/legacy_import`, and the `continuation` argument of the Records and Planning inspect actions.
- A collection past the file bound that moves into the store cannot be exported back to files while it stays that large. That holds today for every store collection of that size.
