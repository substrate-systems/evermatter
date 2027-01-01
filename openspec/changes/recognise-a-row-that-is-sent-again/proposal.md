## Why

An add whose key a row already has was a replay only when its whole payload equalled the stored one. A row that got one more field, or an edit elsewhere, no longer equalled the add that made it. The same add sent again was then refused as an identity conflict, although it said nothing new. The refusal did not say what differed, and its advice was to use a new record ID, which makes a second row for one thing.

An edit that was refused for the id it was given cost a query before the next try. The refusal of a stale id did not say what the row has now, and the refusal of a row's permanent key named neither that nor the row's id.

## What Changes

- An add whose key a live row has is already saved when every value that it sent is in the row as it stands now. The answer is a replay: no new version, no second row, no new event.
- The comparison needs only the row as it stands now. So it holds also for imported rows, rows written by hand in a file and rows edited since. A prepared add, which means to create its row, keeps refusing.
- Any other add with that key stays refused and changes nothing, and declares no field. The refusal names the fields that differ, shows what the row has there and gives the row's current id. Its advice covers both cases: edit the row when it is the same thing, or save another real entry with a value that tells the two apart.
- The store form and the file form of a collection use one comparison, also for an add that waited in the queue. An identical Planning add in the file form was refused until now, and is a replay too.
- A Planning add counts only the values that the caller sent, not the defaults that Planning adds.
- A caller who may not read the whole collection is refused before any comparison, as today. A caller who reads a reference as a marker is not told that a row holding it is already saved.
- `edit_record` reads `delete_fields` beside `options` as the option that it is, and refuses two different values. The advertised schema does not change.
- An edit refused for a stale id, or for the row's permanent key, still changes nothing. The refusal now names the row's current id and the current values of the fields that the edit sent, as far as the caller may read them. Planning items get the same. It says "send it again" only when it shows everything that the edit would replace. Otherwise it names the part that is not shown, such as the text, and the call that reads it.
- `edit_record` takes a new text, as its schema already said. The command behind it refused one.
- The typed tools no longer refuse a permanent key by its shape alone before the command runs. The command takes it where the sent fields have not changed since the row was added (`take-an-edit-that-names-its-row-by-key`). Any other such edit it refuses, still before anything waits in the queue, with the code `ITEM_ID_IS_KEY` in place of `INVALID_ARGUMENT`.

## Capabilities

### Modified Capabilities

- `structured-collections`: an add that says nothing new about a row is answered from the row; a differing add is refused by the names of its fields.
- `records`: a row edit refused for its id shows the row's current id and the values of the fields it sent, or says what to read first; an edit can replace a row's text.
- `planning`: a stale or permanent-key refusal of an item may carry the item's current id and the values that the caller's own query gives.

## Impact

- `src/evermatter/record_resend.py` (new): the comparison and the refusal.
- `src/evermatter/collection_store/writer.py`, `src/evermatter/collection_store/record_inputs.py`, `src/evermatter/records.py`: both append paths ask it.
- `src/evermatter/write_intake.py`: a queued add that ends as a replay says that the row is already saved.
- `src/evermatter/cli_ops.py`, `src/evermatter/public_tools.py`: the advice for an identity conflict, and the moved option.
- `src/evermatter/row_refusal.py` (new): the row's id and values on a refused edit. `src/evermatter/governance/egress.py` calls it before the terminal filter of a refusal, which every surface passes, and `src/evermatter/agent_refusal.py` shows `current_values`.
- `src/evermatter/record_memory.py`, `src/evermatter/operation_entries.py`: the text of a record edit.
- `src/evermatter/planning.py`, `src/evermatter/plan_memory.py`: a Planning add names what its caller sent, and its refusal carries the item's current id.
- `src/evermatter/mutation_terminal.py`: a replay on a row that no save wrote has a receipt without a transition.
- The open change `make-agent-calls-hard-to-misuse` described the shape check, so its text is corrected here.
- The standing requirement "Idempotent append and conflict-safe update" says that one identity with different content refuses. It now yields where the content differs only in what the add did not send. The change says so in a requirement of its own and does not rewrite the standing one, because the open change `move-structured-collections-to-sqlite` rewrites it. The two can archive in any order.
- In that open change the new rule replaces the scenario "Store Planning corrects an exact explicit-identity retry", which kept a refusal in the file form and asked for a proven original insert, and it narrows "Reused identity with different content refuses". The first scenario and its design ruling are corrected there. The second stays, because "materially different" now means a sent value that differs.
