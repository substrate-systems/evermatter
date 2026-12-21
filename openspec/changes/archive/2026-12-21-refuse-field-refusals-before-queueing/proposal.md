## Why

A busy save that the replay is certain to refuse must be refused at the call, never queued and then failed where no caller reads the refusal. Earlier changes did this for values that a declaration refuses. Two cases still queued and failed at replay. A file-backed Planning update that names an undeclared field or deletes a required one was queued. The next step that a Records refusal carries (`retry_with new_fields`) was also lost whenever reading it ran out of the check's budget, and with it the whole refusal.

## What Changes

- A file-backed Planning update whose own changes name a field the plan does not declare, or delete a required one, is refused at the call with the direct update's code and message, where the snapshot checks run.
- A queued or in-flight save that may change the declaration, such as a revision of the plan's manifest, still queues the update.
- The next step of an undeclared Records field runs on its own allowance. When that allowance runs out, the refusal stands without `retry_with`.
- A restricted caller's status-label checks admit each registry overlay once per operation, not once per page.
- The Records requirement says in one place that an undeclared or missing required field is refused at the call on file-backed and store-served collections, and what the refusal carries.

## Capabilities

### Modified Capabilities

- `busy-write-intake`: a busy save's undeclared or missing required field is refused at the call, for Records and for a file-backed Planning update, and an optional next step never costs the refusal.
