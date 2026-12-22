## Why

A store-mode vault that starts with no vectors, after a restore or an import, is embedded twice at the same time. The store's vector drain fills the serving sidecar, and the recall job builds a second sidecar beside it. The two share the machine, so meaning-based search is complete much later than it could be.

## What Changes

- In store mode the drain is the only initial builder. The recall job plans no initial build.
- Recall stays marked as warming until the drain has compared every page once, for pages and for semantic units.
- A migration from another model's vectors, and file mode, do not change.

## Capabilities

### Modified Capabilities

- `multilingual-recall`: who builds the first vectors of a store-mode vault, and when recall is marked as partly covered.

## Impact

`recall_migration.py` and `vault_store/vectors.py`. No reply field and no stored format changes.
