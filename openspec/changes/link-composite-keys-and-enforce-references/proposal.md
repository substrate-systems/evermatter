## Why

A Records field can refer to a row in another collection, but two gaps keep people from using that as a relation.

- **A target with a key of two or more fields is refused.** A catalogue whose rows are identified by `library` and `shelfmark` cannot be a target. A loans collection that already stores both values on every row must therefore copy the title and the author instead of reading them from the catalogue.
- **Nothing can protect a reference.** A save that names a missing row commits with a warning, and a row that others refer to can be retracted or given a new key without a word. That default is right for notes written before their target exists. It is wrong for a collection whose owner wants every link to hold.

## What Changes

- **Composite keys.** A field that declares `references` can name sibling fields for the other parts of the target's natural key: `references: {collection: <ref>, with: {library: library}}`. The declaring field supplies the one key part that `with` does not name.
- **Enforced references.** A declaration can set `enforce: true`. A write that would leave an enforced reference unresolved is then refused, and so is a retract or a key change of a row that an enforced reference names. The default stays as it is: a write warns and commits.
- **Turning enforcement on** is refused while stored values do not resolve, and the refusal lists them.
- Reads, totals, `related`, saved views, SQL `__ref` columns and domain packs treat a composite reference as they treat a single-field one.

No stored row changes, and the store schema does not change.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `collection-row-references`: composite targets, and an opt-in rule that refuses instead of warning.
- `domain-packs`: preview accepts a composite target through the same rule as create.

## Impact

- `structured_collections.py` (declaration and parser), `collection_store/reference_declarations.py`, `collection_store/reference_index.py`, `collection_store/reference_report.py`, `collection_store/writer.py`, `query_engine/reference_resolution.py` and the callers that pass a row's reference values.
- The manifest description that agents read, and the Records documentation.
