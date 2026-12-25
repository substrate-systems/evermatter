## Why

A busy save that the replay is certain to refuse must be refused at the call, never queued and then failed where no caller reads the refusal. Three cases still queued and failed at replay: a file-backed Planning add of a field that the plan does not declare, a file-backed Records edit by row id of such a field, and a save to a manifest path that no file holds.

## What Changes

- A file-backed Planning add whose item names a field that the plan does not declare, and names no parent and no area, is refused at the call with the direct add's code and message, where the snapshot checks run.
- A file-backed Records edit by row id, whose row the snapshot holds at the version the id names, is refused at the call for a field that the collection does not declare, with the direct edit's code, message and `retry_with new_fields`, where the snapshot checks run.
- A Records or Planning save whose `collection` is a manifest path that names no file is refused at the call with `COLLECTION_NOT_FOUND`, the direct call's code and message.
- Each of the three still queues while an open save may change a declaration, as the earlier field and folder-path refusals do.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: two new requirements, one for the undeclared field of a file-backed Planning add or Records edit by row id, one for a manifest path that no file holds.
