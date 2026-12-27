# Proposal

## Why

The same thing sometimes gets two rows: a concert saved once from the ticket and again from the programme. An agent can take the second row out with `records.retract`, but the store does not know which row stands for it now. The reason text may say so, and nothing reads it. Whoever holds the removed row's id, in a page or an earlier conversation, is told only that the row does not exist.

A change of a list's key has the same gap. `restructure` moves a row to a new key by removing it under the old one, and the old id then leads nowhere, although the server itself made the move.

## What Changes

- **A removal can name the row that stands in for the removed one.** `records.retract` takes `replaced_by`, the id of a current row of the same collection.
- **A move names it unasked.** When a rekey, a split or a merge takes a row out under its old key and stores it under another, the server records the new row as the replacement.
- **The old id leads to the new row.** A read, an edit or a history call by the removed row's id answers with the id of the row that replaces it.
- **Nothing is dropped in silence.** The removal's reply names the fields that only the removed row held, and the rows that link to it.

Nothing merges by itself, and the server never proposes that two rows are one. Two rows with one name can be two real things.

## Impact

- `records` capability: retraction, row history and the refusal of a removed row's id.
- Store: no new table and no new schema step. It uses a column that a retraction leaves empty today, and ships in the same release as `let-agents-manage-structure`, whose step an earlier release already refuses to open.
- The Rust save path and read path must know the replacement before they serve a retraction or a removed id. Until then those calls go to Python.
