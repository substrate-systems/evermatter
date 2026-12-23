## Why

A store-mode vault that starts with no vectors, after a restore or an import, is embedded twice at the same time. The store's vector drain fills the serving sidecar, and the recall job builds a second sidecar beside it. The two share the machine, so search by meaning is complete much later than it could be.

## What Changes

- In store mode the drain embeds the pages that the store owns, and the recall job embeds only the other eligible files, both into the serving sidecar. No second sidecar is built.
- Recall is marked as warming until both are done, and while a backlog of failed pages waits.
- After a migration from another model's vectors, the drain compares every page of the new sidecar, and recall is marked meanwhile. The job's extra pass before it removes the old sidecar goes, because the drain's cursor names the writes that the pass looked for.
- File mode does not change.

## Capabilities

### Modified Capabilities

- `multilingual-recall`: who builds the vectors of a store-mode vault, and when recall is marked as partly covered.

## Impact

`recall_migration.py` and `vault_store/vectors.py`. No reply field and no stored format changes; the existing mark appears in more cases. Doctor and the runtime status describe the job alone, so a store-mode vault can read as current there while the drain still works. That is not fixed here.
