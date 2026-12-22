# Proposal

## Why

An edit of a Records row names the row by its id, and the id carries the version the caller saw. When any change reached the row after that version, the edit is refused `STALE_ITEM`, even when that change touched other fields only. The edit then means the same on the current version, but the caller must query again and resend it. An agent often does not, so the save is lost.

## What Changes

- An edit by a stale row id of a store collection applies to the row's current version when no field that the edit changes, and not the body when the edit gives one, differs between the version the id names and the current one. The current version guards the write as before.
- The edit's receipt keeps the version the caller named as `named_item_hash`, beside `before_item_hash`, the version the edit was applied to. Row history shows both, so history never states that the edit was made against a version it was not.
- The reply carries `applied_to_current`, which names the stale id, the id the edit was applied to, and one sentence that says so.
- A busy save checks the same rule before it queues, so a stale edit that the save would apply is queued, not refused.
- An edit that changes a field that moved keeps the `STALE_ITEM` refusal with the current id. So does an edit whose named version the store no longer keeps, an edit of a file collection, and an edit by a caller limited to some fields.

## Capabilities

### Modified Capabilities

- `records`: the requirement "A row id resolves one row".

## Impact

Code: `record_memory.py` (the binding of an update and the busy check), `collection_store/preview.py` (`rebase_row`), `collection_store/row_binding.py` (`moved_fields`), `collection_store/record_inputs.py` and `collection_store/writer.py` (the receipt's named version), `records.py`, `mutation_terminal.py` and `record_governance.py` (the receipt field), `collection_store/history.py` (the revision field).

Undo: revert the change. It migrates no stored data. A receipt written while it was live keeps its extra field, which earlier readers ignore.
