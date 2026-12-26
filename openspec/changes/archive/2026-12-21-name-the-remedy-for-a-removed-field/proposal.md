## Why

A revise cannot remove a field that any current item still holds, even as a blank. It refuses with `SCHEMA_UNKNOWN_FIELD` "item uses fields outside the schema" and names no item and no remedy. A Records caller has no call that removes a field from an item: the update tool sets values but never deletes one, although the store's update already can. The owner is left with a field that no item uses and no way to drop it.

## What Changes

- The Records update tool gains `delete_fields`, a list of declared field names that the update removes from the item. It uses the store's existing field deletion and the ordinary update guards, sources and history. A required field cannot be deleted, as today for any update that leaves a required field absent.
- A store-mode revise refused because a removed field is still held by some current item names the field, how many items hold it, up to ten of their item keys, a Records `query` that lists all of them, which also reads a Planning collection: the filter `{"not": {"field": "<field>", "op": "is_missing"}}` on a filterable field, or else a select of the field that keeps the rows that return it and the call that removes the field from an item: a Records update with `delete_fields`, or a Planning update that sets the field to `null`. For a required field it says to make the field optional with a revise first.
- A field held only as blanks refuses in the same way; nothing removes it automatically. The earlier automatic drop on this branch is removed.
- The revise contract is otherwise unchanged: the revise still refuses before any write and changes nothing when it fails. A manifest edit applied through edit-back is still held as a view correction, now with this reason.
- File-mode collections keep the current refusal. File mode is being retired.

Clearing thousands of items still takes one update per item. A store-side bulk removal is left to a later change if owners need it.

## Capabilities

### Modified Capabilities

- `structured-collections`: the Records update can delete fields, and a store-mode revise refused by a removed field names the items and the call that clears them.

## Impact

The Records tool layer (`record_memory` update arguments and their validation), `records.update_record` wiring, the store revise refusal in `collection_store/writer.py` and `collection_store/removed_fields.py`, and tests in the record tool, writer, Planning and edit-back suites. No schema, receipt or event format changes.
