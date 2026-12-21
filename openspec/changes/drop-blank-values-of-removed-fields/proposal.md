## Why

A collection cannot lose a field that its items hold only as blanks. A revise validates every current item against the proposed schema, and an item that holds the removed field as `""`, `null`, `[]` or `{}` fails that check as an unknown field. The revise refuses with `SCHEMA_UNKNOWN_FIELD` and no remedy. A caller can clear the field item by item, with a Records `bulk_upsert` that replaces the items or a Planning update that sets the field to `null`, but nothing tells it so, and for thousands of blank items that is the wrong job to hand an agent.

## What Changes

- A store-mode revise that removes a field drops that field from each current item that holds it only as an empty value. This holds for Records and Planning collections and for a manifest edit applied through edit-back, and the dry-run validate reports the same outcome.
- The store writes each such item as a new item version through the route's own single-item transition (`update` for Records, `plan_update` for Planning, `view_edit` for edit-back), in the same mutation as the revise and before the revise transition. A failure anywhere leaves no rewrite and no revise.
- A revise rewrites at most the store's revise rewrite limit of items, so the writer hold stays short. Above it, the revise refuses before any write and names the remedy below.
- The revise result reports how many items lost the field. The revise receipt's `before_container_hash` is the container hash after the rewrites; the caller's guard is checked before them.
- A revise refused because a removed field still holds a value, or because the blanks exceed the limit, names the field, how many items hold it, up to ten of their item keys, the query that lists all of them (`exists` on the field) and the call that clears them: a Records `bulk_upsert` of the items without the field, or a Planning update with the field set to `null`. For a required field it says to make the field optional with a revise first.
- File-mode collections keep the current refusal. File mode is being retired.

## Capabilities

### Modified Capabilities

- `structured-collections`: a store-mode revise drops removed fields that current items hold only as empty values, within a bounded rewrite, and its refusal names the items and the calls that clear them.

## Impact

`collection_store/writer.py` (`_prepare_revision`, `revise_collection`, the edit-back revise route) and `collection_store/removed_fields.py`, with tests in the writer, typed-storage, summary, Planning and edit-back store suites. No schema, receipt or event format changes; the mutation result gains a count of rewritten items. The rewritten versions are recorded under the manifest that is current before the revise, which the revise replaces in the same mutation, so no reader sees them under the old manifest.
