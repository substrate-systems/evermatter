## Why

A Records field can refer to a row in another collection only when one field identifies that row. A catalogue whose rows are identified by a library and a shelfmark cannot be a target. A loans collection that already stores both values on every row must therefore copy the title and the author, and the copies drift from the catalogue.

## What Changes

- A reference can name a source field for every part of the target's natural key: `references: {collection: <ref>, key: {library: lending_library, shelfmark: item_mark}}`. The left side is the target's key field, and the right side is the field of this row that supplies it.
- Reads, totals, `related`, saved views, inverse expansion, SQL `__ref` columns, write warnings and domain packs treat this reference as they treat a single-field one.
- A plain query, a timeline or the read of one row refuses a path through a reference before it runs. A plain query's refusal names the typed query that follows the link. Before, it failed as a busy store.
- The default does not change: a write that names a missing row commits and warns.

No stored row changes, and the store schema does not change.

A later change adds an opt-in rule that refuses a write instead of warning. It is separate because it refuses saves, which is its own risk, and because linking is useful without it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `collection-row-references`: a target may have a composite natural key.
- `domain-packs`: preview accepts a composite target through the same rule as create.

## Impact

- `record_formats.py` (the refusal of a path through a reference), `structured_collections.py` (declaration and parser), `collection_store/reference_declarations.py`, `collection_store/reference_index.py`, `query_engine/reference_resolution.py`, `query_engine/reference_report.py`, `record_governance.py` (the inspection reply), `domain_packs/plan.py` (its fix text), and the callers that pass a row's reference values.
- The manifest description that agents read, `docs/records.md`, and a downgrade section in `docs/release.md`.
