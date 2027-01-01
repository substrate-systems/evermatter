# Take an edit that names its row by key

## Why

An agent often names the row it edits by the row's permanent key (`record_id`), not by its versioned `id`. Such an edit is refused, because a key names no version and so does not say what the agent read. The agent then finds the id and sends the edit again, and the refused save stays open.

The refusal protects a value that someone else wrote after the agent read the row. For most of these edits there is no such value: the fields that the edit writes have not changed since the row was added. The store can prove that.

## What changes

- `edit_record` takes a row's key where nothing that the edit writes changed since the row was added.
- Every other edit by key is refused as today. The refusal also names the fields that changed.
- A busy save takes the same check as the commit.

Not part of this change: plan items, a retraction, a collection that is kept in files, and a row that moved from files into the store. Their key is refused as today.

## Impact

- Code: `collection_store/row_binding.py`, `collection_refs.py`, `record_memory.py`, `row_refusal.py`.
- It narrows "A Record Key Is Refused Before The Write Is Admitted" in `make-agent-calls-hard-to-misuse`.
- Goals: reliable saves.
