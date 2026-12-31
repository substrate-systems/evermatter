# Proposal

## Why

`add_record` takes a `sensitivity` argument of its own. On a collection that declares no `sensitivity` field, the call was refused with `SCHEMA_UNKNOWN_FIELD`, and the agent had to send it again with `new_fields`. The caller cannot know which fields a collection declares, and the server can add this one by itself.

## What changes

- The argument asks for its field. `add_record` with `sensitivity` runs as the same call with `sensitivity` in `new_fields`: the field is added and the row is saved with its label, in one call.
- Every bound of `new_fields` stays. Where the server may not add the field, because capture is not silent or the manifest has a layout that takes no added field, the row is refused as an undeclared field, held, and answered with the proposed `revise`.
- A collection's own `sensitivity` field of another type is never changed. The row's validation judges the label against it.
- A labelled row that waits in the queue keeps the refusals that it gets before it is queued.

## Not in this change

- A class that the caller writes inside `item` or `changes` keeps today's refusal and its retry. `edit_record` has no `sensitivity` argument.
- No change to the store, its writer or a tool's schema.

## Impact

- Code: `public_tools.py`, `record_memory.py`, `commands.py`.
- Spec: `sensitivity-classification`.
