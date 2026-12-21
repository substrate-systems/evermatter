# Proposal

## Why

A reference between Records collections is always soft. An owner cannot declare one-to-one, and cannot protect a row that other rows depend on. A retract of a parent row leaves its children naming nothing, and the only signal is a warning.

One-to-one is declared today only by making the reference field the child's natural key, and a natural key cannot change after create. `unique` gives one-to-one on a reference field that is not the natural key, added by a revise. It compares one stored form at a time: a row ref and the parent's key string remain two values, so an agent that writes both forms can still give one parent two children. The agent guidance writes the key form. This supersedes `make-collections-relational`'s design sentence that `unique` closes the two-form gap, and its proposal's parity row that one-to-one is partial "until `unique`".

A filter, select or ordering through a reference runs on the base-row path, with a Python lookup per base row. Governed SQL already joins a child to its parent, so a typed row page can run the same path in SQL instead of a Python lookup per row; it stays within the same row-visit budget.

This change was split from `make-collections-relational`, so that silent-path references, measurement units and saved SQL views ship without waiting on it.

## Decision

1. Reference integrity is opt-in per reference: `unique` for one-to-one, and `on_retract: "refuse"` to protect a row that others depend on. The default stays a warning.
2. A typed row page with no aggregate, through a single-valued reference, may run as one SQL join that gives the same answer and visit charge as the base-row path.
3. A row read names the collections that refer to the row, with a count, so a reader finds a row's children without knowing the schema.

## What Changes

- **`unique` on a single-valued, single-field reference.** At most one current row holds a given value, compared in a canonical form computed from the value alone, through a partial unique index on the declaring collection's projection, like a Postgres UNIQUE index. Rows with no reference are exempt. Nothing of the target is read.
- **`on_retract: "refuse"` on a reference.** A retract of a target row that current rows resolve to is refused, and so is a re-key while a referrer holds the old key. Declaring it needs write authority on the target collection. The refusal names only what the writer could read as an inverse.
- **`referred_by` on a row read.** Each readable referring collection, its field and its count of readable referring rows; an unreadable referrer adds nothing.
- **A path through a reference as one SQL join.** A typed row page's filter, select or ordering through a single-valued reference may run as one join under the caller's own admission. Every aggregate stays on the row scan. This modifies the canonical rule that a path runs "not as SQL joins".
- **Carried from `make-collections-relational`'s review.** Saved-view withholding decided on the resolved manifest path; one release point for every egress of manifest text; a stronger recall test.

## Capabilities

### Modified Capabilities
- `collection-row-references`: `unique` and `on_retract` options, `referred_by` on a row read, and a path through a reference that may run as one SQL join.

## Impact

- Code: `structured_collections.py` (declarations), `collection_store/writer.py` (writes, revival and `retract_record`), `collection_store/bulk_inputs.py` (bulk and import), `collection_store/reference_index.py`, the row read in `records.py`, and the typed query path in `query_engine`. No tool schema changes: the options ride the existing manifest `references` of a create or revise.
- Ordering: the join is built on this branch. Integrity, `referred_by` and the carried items build after `make-collections-relational` merges, on top of it.
