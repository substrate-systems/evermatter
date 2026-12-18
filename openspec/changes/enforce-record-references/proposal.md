## Why

A Records or Planning field can refer to a row in another collection, but nothing keeps the reference true. A write that names a missing row commits with a warning, and a retract can remove a row that other rows still name. An owner who wants a relational database's guarantee for one reference has no way to ask for it.

## What Changes

- A reference can declare `enforce: true`. It works for single-field and composite references.
- Enforcement binds a writer from whom nothing is withheld, such as the owner. A write that adds a value naming no stored row is refused with `REFERENCE_NOT_FOUND`. A retract or key change of a row that another row still names is refused with `RECORD_STILL_REFERENCED`.
- A writer with restricted access keeps today's behaviour on every reference: the write commits and warns.
- Turning enforcement on is refused while stored values do not resolve. Turning it off always works.
- An import treats an unresolved enforced value as an ordinary rejected row.

A reference without `enforce` does not change. There is no cascade, and no write renames a key together with the rows that name it.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `collection-row-references`: a reference can refuse writes that would leave it unresolved.
- `records`: the read bound of an import batch allows the lookups of an enforced reference.

## Impact

- `structured_collections.py` (declaration), `collection_store/writer.py` (writes, retract, revise), `collection_store/bulk_inputs.py` and `collection_store/importer.py` (row rejections), `collection_store/preview.py`, `collection_store/reference_declarations.py`, `collection_store/reference_index.py`, and `cli_ops.py` (remediation for the new codes).
- The manifest description that agents read, `docs/records.md`, and the downgrade section in `docs/release.md`.
- No store schema change and no change to stored rows.
