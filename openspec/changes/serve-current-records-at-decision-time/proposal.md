# Serve current Records at decision time

## Why

People keep current state in Records so that an agent can answer from it. Today an agent can still answer from rows that are out of date.

- Recall reached the collection by a strong route and then dropped its rows for lack of room. `next_action` still pointed at the skills catalogue, so nothing told the agent to read the rows.
- Only rows that recall serves in last-change order carry `changed`, the time of their last change. Rows in a declared order and `query_records` rows do not. So a renewal date that passed after the row last changed looks the same as one that is still ahead.
- A newer note that corrected the collection never reached the rows; that cause is proposed separately (`bring-newer-notes-to-records-rows`).

Two constraints shape the fix. Room in recall alone does not deliver the rows a question needs, and an agent easily skips a next step written as prose. So recall keeps a strongly reached collection and its currency visible, and the complete answer comes from a structured `next_action` that carries the full query call.

## What Changes

- **Room and a next step for a strong reach.** When a turn strongly reaches a Records collection, the `records` block gets its own bound outside the packet's `max_chars`, as the skills catalogue has. The strong routes are the shipped ones, plus a link to the collection from the page of an Entity that the turn resolves. Each served row carries its row id, and an entry says how many rows it left out. When rows were still cut, `next_action` becomes `records_query`, with the full `query_records` call: collection, columns and order. A weak route gets a header and the call, never rows.
- **Rows say how current they are.** Every `query_records` row and records-block row from the store carries `changed`, the time of its last change. A row whose `date` field holds a value later than its last change and earlier than today carries a note that the date has passed since the row last changed. The note reads field types and times only, and it decides nothing.
- **Proof on real models.** Two seeded cases replay on real models, red on the base and green on the branch: rows cut on a strong route, and a renewal date that passed with no change since. If base already passes the passed-renewal case on 2 of 3 draws, that case is admitted as a regression and no gain from the note is claimed. This change takes over tasks 2.3 and 2.4 of `serve-records-in-recall`.

## Capabilities

### Modified Capabilities

- `context-activation`: a strongly reached collection's records block has its own bound, an Entity page's link is a strong route, served rows carry their id and currency, and a cut read gives a `records_query` next step.
- `vault-skills`: a cut Records read outranks the catalogue's `skill_check`.
- `records`: rows carry `changed` and a date-passed note.
- `agent-prominence-control`: the shared correction rule says that the agent fixes a Records row with `edit_record` when the person, or a note that it already read, shows the row is out of date. It does not search for such a note.

## Impact

- Recall: `records_digest`, the activation wrapper in `commands.py`, `read_next_action`, the retrieve hook renderer and its copies, and the activation conventions registry.
- Records reads: `records_rows`, the `query_records` store path and a new `record_currency` module.
- No stored data changes: the collection store and the due-state projection keep their versions.
- On strong routes, the records block's bound, `records_max_chars`, becomes extra size beyond `max_chars` rather than a share of it. Charged characters grow by at most that bound, and serialized bytes grow beyond it, because serialization adds bytes the charge does not count.
- The shipped skill guidance, the shared capture correction rule and one user note change. The tool descriptions do not change.
