# Proposal

## Why

An item keeps its identity when its key fields are corrected. A later row with the former key derives that same identity.
A bulk save then replaced the corrected item with that row and reported `updated`. The correction was undone, or a new item took the place of the old one, and nothing said so.
A single append already refuses such a row.

## What Changes

- A bulk save (`bulk_upsert`) refuses a row whose derived identity belongs to an item that now has another complete natural key. The code is `RECORD_NATURAL_KEY_CONFLICT`.
- The refusal names both cases. The same item is left out or updated by its item key. A new item is appended alone with a new UUID as its item key.
- When another item already holds the row's natural key, the refusal names that item, as before.
- An import does not change: the row of its file still replaces the item. A refusal there could stop the refresh of a connected list.

## Alternatives

- **Give such a row a new identity without asking.** The same rows sent again after a correction would then add each corrected item a second time.

## Capabilities

### Modified Capabilities

- `records`: one more row outcome of the bulk save.

## Impact

A bulk save with `on_reject` `abort` that holds such a row now writes nothing, and with `skip` it leaves that row out. It covers lists in a store and lists kept in files. The change stores nothing and adds no setting.
A bulk save cannot reach a corrected item under either key: the new key was already refused, because the item keeps its first identity. A list that is sent regularly therefore leaves that row out, or updates the item by its item key.
Two corrections are still undone when the same rows are sent again, as before: a corrected value outside the key, and a key field that was cleared. The row then counts as `updated`.
