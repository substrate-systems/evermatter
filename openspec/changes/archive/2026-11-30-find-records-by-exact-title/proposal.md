# Find Records by exact title

## Why

A named work can appear in several Records collections. Today a caller must discover the collections and query each one to find the matching rows.

## What Changes

- Add exact-title lookup to the Records read tool. Return the matching rows with their source collections so the caller can distinguish works with the same title.
- Let a native Records collection declare which indexed text field holds the title.
- Search collections whose read rules cover every row for the caller. Report partial coverage when a visible collection needs row-by-row decisions.

## Capabilities

### Modified Capabilities

- `records`: Add a bounded exact-title lookup across eligible Records collections.

## Impact

The Records read tool gains an exact-title mode. Collection manifests supply the title field, and the existing typed index serves the equality query. Callers can still list collections or query a named collection through the same tool.
