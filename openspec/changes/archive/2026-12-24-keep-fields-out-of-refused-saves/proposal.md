# Proposal

## Why

A Records add or update with `new_fields` declared its fields in one commit and saved its row in another. When only the row's commit refused the row, for example because its `item_key` named another row, the save ended as refused and the field stayed declared. The collection then had a column that no row uses and nobody asked for.

## What Changes

- On a collection that the store serves, the row's transaction declares the fields and writes the row. A refused row rolls the declaration back.
- The audit keeps one event for the fields and one for the row, both or none.
- A file-backed collection, and the window fields of Planning, keep their two steps. A file-backed collection has no transaction that can hold both writes. The window fields are standard fields of every plan, not fields that one row brought.

## Capabilities

### Modified Capabilities

- `records`: a refused save that adds fields leaves the manifest of a store collection as it was.

## Impact

- `record_memory` and the collection store's writer. The store's schema, the reply and the refusals do not change.
