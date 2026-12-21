# Proposal

## Why

A reference between Records collections is always soft. An owner cannot declare one-to-one, and cannot protect a row that other rows depend on. A retract of a parent row leaves its children naming nothing, and the only signal is a warning.

A child whose natural key is its reference field holds at most one row for each stored value of that field. A canonical row ref and the parent's key string are two stored values that name one parent, so two child rows can still name one parent.

A filter, select or ordering through a reference runs on the base-row path, row by row, within the row-visit budget. Governed SQL already joins a child to its parent, so a typed query could run the same path as one join.

This change was split from `make-collections-relational`, so that silent-path references, measurement units and saved SQL views ship without waiting on it.

## Decision

1. Reference integrity is opt-in per reference: `unique` for one-to-one, and `on_retract: "refuse"` to protect a row that others depend on. The default stays a warning.
2. A typed path through a single-valued reference may run as one SQL join that gives the same answer as the base-row path. This decision is a placeholder: it needs its own design and a blind critic before any build.

## What Changes

- **`unique` on a reference.** At most one current row holds a given normalised value. A row ref and a key string that name one parent conflict.
- **`on_retract: "refuse"` on a reference.** A retract of a target row that current rows resolve to is refused, and so is an update of that row's natural-key value. Declaring it needs write authority on the target collection.
- **A path through a reference as one SQL join.** A typed filter, select or ordering through a single-valued reference may run as one join under the caller's own admission. This modifies the canonical rule that a path runs "not as SQL joins".

## Capabilities

### Modified Capabilities
- `collection-row-references`: `unique` and `on_retract` options, and a path through a reference that may run as one SQL join.

## Impact

- Code: `structured_collections.py`, `collection_store/writer.py`, `record_governance.py`, and the typed query path in `query_engine`.
- Ordering: the build waits on the open changes to the retract path and the store writer.
- Open points: `design.md` lists the points that a critic of this change must settle before the build starts.
