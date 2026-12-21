## Why

A Records collection cannot lose a field that its items hold only as blanks. A revise validates every current item against the proposed schema, and an item that holds the removed field as `""`, `null`, `[]` or `{}` fails that check as an unknown field. The revise refuses with `SCHEMA_UNKNOWN_FIELD` and no remedy, and no other call removes a field from an item. The owner keeps a field that no item uses.

## What Changes

- A revise through the Records revise operation that removes a field drops that field from each current item that holds it only as an empty value: `null`, an empty string, an empty list or an empty object.
- The store writes each such item as a new item version, in `bulk_upsert` transitions of at most 500 items each. They carry the revise's rationale and commit before the revise transition, in the same atomic mutation. A failure anywhere rolls back the rewrites and the revise together.
- The revise transition stays one content-free lifecycle event. Its `before_container_hash` is the container hash after the rewrites, so the audit chain stays continuous. The guard that the caller sent is checked against the container before the rewrites.
- A removed field that holds any other value in some item still refuses with `SCHEMA_UNKNOWN_FIELD`. The refusal now names the field, how many items hold a value in it and up to ten of their item keys, and tells the caller to empty that field in those items, or delete them, then revise again.
- Planning collections and a manifest edit applied through edit-back keep the current refusal. Their history and receipt formats accept no item rewrite inside a revise.
- File-mode collections keep the current refusal. File mode is being retired.

## Capabilities

### Modified Capabilities

- `structured-collections`: a revise drops removed fields that current items hold only as empty values, and the refusal for a removed field with a value names the items that hold it.

## Impact

`collection_store/writer.py` (`_prepare_revision`, `revise_collection`) and a new `collection_store/removed_fields.py`, with tests in the writer, typed-storage and summary store suites, and edit-back and Planning cases that prove the refusal stays. No schema, receipt or event format changes. A revise that empties many items holds the store writer for the whole rewrite, because the rewrite and the revise commit together.
