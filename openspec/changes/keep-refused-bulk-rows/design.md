## Context

`bulk_upsert` returns a normal result with one outcome per row. `record_memory._name_unapplied_rows` adds `unapplied`: the positions of the rows that were not saved. These are the refused rows, and under `abort` every row that was not already there.

| Path | Unsaved rows today |
|---|---|
| Direct | nothing is kept: `keep_exit` runs only for an exception, and this call returns |
| Queued, then replayed | the receipt ends `SAVE_INCOMPLETE` with the whole input; `_take` refuses to redeem it, because the queue insert sets no `kept_custody` |
| Redeem of a kept save | the row stays open with its whole input, so a second redeem would insert again each saved row that has no complete natural key |
| Result lost after a commit | `_PartialResultLost` says `committed: true`, and nothing is kept |

Doing nothing leaves the reply as the only trace. A held copy per row was ruled out earlier (decision 11 of the change that added bulk upsert), since one call can refuse hundreds of rows.

## Goals / Non-Goals

- Goal: no unsaved row of a bulk save disappears when the agent drops the reply.
- Goal: finishing the entry never inserts a row twice and never overwrites a newer value.
- Not a goal: rows refused by a file import. Its job keeps its own report, and its source file stays.
- Not a goal: a new table or state.

## Decisions

**1. One ending for the three paths.** When a direct, replayed or redeemed bulk call ends with `unapplied`, one function writes a fresh entry with the unsaved rows of the call that ran. When that call came from an entry or a receipt, the same transaction closes the old one. Nothing is renumbered in place. Decision 7 covers the calls that never reach this ending.

**2. Content.** The entry holds the rows that `unapplied` names, taken from the call that ran, after overrides. The row outcomes are listed for those rows only, in the same order. The other arguments stay as sent. When the call stated no `effective_at`, the entry states the time of the first attempt, so that a later finish does not move the date.

**3. Guard.** The entry's `expected_container_hash` is the collection's hash after the call: `after_container_hash` under `skip`, else the hash that was sent. It comes from the stored result, because the reply that `_settle_committed` receives does not carry it.

**4. Redeem.** The existing rule stands: a redeem runs only while the collection is unchanged, and no override may move the guard (`write_intake_guard`). After any other write to the collection, the entry shows its rows, and the agent sends them as a new save.

- An override of `rows` replaces the whole list. It must hold as many rows as the entry, in the same order, else it is refused before dispatch. A shorter list would otherwise end the entry and lose the rest.
- The merged rows are stored with the claim before dispatch. The sweep after a crash reads them together with the call's terminal. Without a terminal the entry becomes read-first.
- A row refused as `DUPLICATE_ROW_KEY` or `RECORD_NATURAL_KEY_CONFLICT` cannot be redeemed unchanged: alone, it would overwrite the row that was saved. The redeem is refused until its key fields change.

**5. Closing by a later save.** `carries` accepts no corrected bulk row, so this needs a rule per row. A later save of the same scope and collection answers a kept row when both hold:

- the complete natural key is the same;
- every value is equal, except in the fields that the row's outcome refused.

A row without a complete natural key is never answered this way. The entry is superseded, with its input kept, only when each of its rows is answered. A save that answers some of them changes nothing.

**6. Reply.** The reply gains the one reference and one sentence with the number of rows kept. When the entry could not be kept, it says so in the existing `not_kept` words. The ending skips a reply that carries `queued_write`, and a replay whose entry is already closed.

**7. Lost results.** `_PartialResultLost` of a `skip` call keeps the whole call as a read-first entry, because the saved rows are unknown. A process that dies between the commit and the ending is covered where a claim holds the arguments. For a save without a claim it stays a gap, and the spec names it.

**8. Limits.** A preview, a validation, an authority refusal and a delegated session keep nothing, as today. The entry holds only what this caller sent, in this caller's scope, with the outcomes that its own reply showed.

## Risks / Trade-offs

- In a collection without a natural key, the usual correction is a new save, which never closes the entry. Only a redeem or a dismissal does. A Cloud cell has no dismissal yet, so there such an entry can only be redeemed.
- Each open entry uses one of the caller's 64 kept places. It is one per bulk call, and identical calls share it.
- The save notice drops an entry after 7 days. The list and the daily review must still show it, so the count of failed saves belongs in the standing check.
- A busy collection changes often, so a redeem will often be refused. The entry then serves as the record of what is missing, not as a button.

## Proof

Tests 1 to 11 must fail before the change:

1. `skip` with one good and three refused rows: one entry with the three rows.
2. `abort` with the same rows: one entry with all four.
3. The guard of the entry through the default compact reply: a redeem straight after the call runs.
4. A redeem after another write to the collection writes nothing and shows the rows.
5. A redeem that is partly refused again: the saved rows are in the collection once; a new entry holds the rest; the old one is closed.
6. An override with fewer rows is refused, and the entry keeps all of them.
7. A crash after a redeem whose rows were replaced: the sweep keeps the right rows.
8. A duplicate key under `skip`: an unchanged redeem is refused, and the saved row keeps its values.
9. A lost result: a read-first entry.
10. A corrected save with the same keys supersedes the entry; the same key with another changed value does not; some of the rows do not.
11. A replayed save: the entry can be redeemed.
12. Guards that pass before and after: a bulk save without a refused row writes no entry; a restricted caller sees nothing that its own reply did not show; at the limit the reply says that nothing was kept.

First, before the build: put one such entry in a sandbox by hand and run an ordinary daily review three times. If the review does not lead to the missing rows, the entry alone does not reach the goal, and the review needs an item for it.

## Undo

Revert the patch. The entries are ordinary kept rows that the earlier release reads.
