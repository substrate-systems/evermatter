## Why

An add whose key a row already has was a replay only when its whole payload equalled the stored one. A row that got one more field, or an edit elsewhere, no longer equalled the add that made it. The same add sent again was then refused as an identity conflict, although it said nothing new. The refusal did not say what differed, and its advice was to use a new record ID, which makes a second row for one thing.

## What Changes

- An add whose key a live row has is already saved when every value that it sent is in the row as it stands now. The answer is a replay: no new version, no second row, no new event.
- Any other add with that key stays refused and changes nothing. The refusal names the fields that differ and gives the row's current id, so one edit can finish the work. It never advises a new ID.
- The store form and the file form of a collection use one comparison, also for an add that waited in the queue.
- A Planning add in the store form counts only the values that the caller sent, not the defaults that Planning adds.
- A caller who may not read the whole collection is refused before any comparison, as today. A caller who reads a reference as a marker is not told that a row holding it is already saved.
- `edit_record` reads `delete_fields` beside `options` as the option that it is, and refuses two different values. The advertised schema does not change.

## Capabilities

### Modified Capabilities

- `structured-collections`: an add that says nothing new about a row is answered from the row; a differing add is refused by the names of its fields.

## Impact

- `src/evermatter/record_resend.py` (new): the comparison and the refusal.
- `src/evermatter/collection_store/writer.py`, `src/evermatter/collection_store/record_inputs.py`, `src/evermatter/records.py`: both append paths ask it.
- `src/evermatter/write_intake.py`: a queued add that ends as a replay says that the row is already saved.
- `src/evermatter/cli_ops.py`, `src/evermatter/public_tools.py`: the advice for an identity conflict, and the moved option.
- The standing requirement "Idempotent append and conflict-safe update" says that one identity with different content refuses. It now yields where the content differs only in what the add did not send. The change says so in a requirement of its own and does not rewrite the standing one, because an open change rewrites it. The two can archive in any order.
