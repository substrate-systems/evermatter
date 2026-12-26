# Proposal

## Why

An edit of a Records row names the row by its id, and the id carries the version the caller saw. When any change reached the row after that version, the edit is refused `STALE_ITEM`, even when that change touched other fields only. The edit then means the same on the current version, but the caller must query again and resend it. An agent often does not, so the save is lost.

A page parameter takes a page's short id, but not the page's stored id without its scheme, nor the first part of a short id without its version. An agent that keeps either form gets an answer that the page does not exist.

## What Changes

- An edit by a stale row id of a store collection applies to the row's current version when nothing that the whole edit writes moved since the version the id names. The whole edit includes the changes of a held candidate that it resumes, its body, and the fields of a write that it corrects. A field moved when a later version recorded a value of it, also at a past effective time. The current version guards the write as before.
- The edit's receipt keeps the version the caller named as `named_item_hash`, beside `before_item_hash`, the version the edit was applied to. Row history shows both, so history never states that the edit was made against a version it was not. This holds also for an edit that adds fields with `new_fields`.
- The reply carries `applied_to_current`, which names the stale id, the id the edit was applied to, and one sentence that says so.
- A busy save runs the same check before it queues, and then checks the values as for a current id, so it queues only an edit that the save would apply.
- An edit that writes something that moved keeps the `STALE_ITEM` refusal with the current id, and the refusal names the fields that moved. An edit whose named version the store no longer keeps or cannot tell from another, an edit of a row that was retracted in between, an edit of a file collection, and an edit by a caller limited to some fields keep the refusal without those names.
- A value that names no ref, path, short id or title is tried as a page's stored id without its scheme, then as the first part of a short id. Several visible pages with that first part refuse as ambiguous. The order of the existing steps stays.

## Capabilities

### Modified Capabilities

- `records`: the requirement "A row id resolves one row", and four new requirements: when a stale edit applies, what counts as moved, what a busy save checks, and which version the receipt keeps.
- `command-surface`: the requirement "Every Page Parameter Takes A Title Or A Short Id".

## Impact

Code: `collection_store/row_binding.py` (`named_version`, the one check), `collection_store/record_inputs.py` (`update` runs it on the merged edit), `collection_store/writer.py` (the receipt's named version), `record_memory.py` (the binding of an update, `new_fields` and the busy check), `collection_refs.py` (the refusal), `records.py`, `mutation_terminal.py` and `record_governance.py` (the receipt field), `collection_store/history.py` (the revision field), `page_names.py` (the page resolver).

Undo: revert the change. It migrates no stored data. A receipt written while it was live keeps its extra field, which earlier readers ignore.
