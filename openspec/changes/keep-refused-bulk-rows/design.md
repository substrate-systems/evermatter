## Context

`bulk_upsert` returns a normal result with one outcome per row. `record_memory._name_unapplied_rows` adds `unapplied`: the positions of the rows that were not saved. These are the refused rows, and under `abort` every row that was not already there.

| Path | Refused rows today |
|---|---|
| Queued, then replayed | `write_intake._incomplete_save` ends the row `SAVE_INCOMPLETE`; the input stays and can be redeemed |
| Redeem of a kept save | the same function; the row stays open |
| Direct | nothing is kept, because `keep_exit` runs only for an exception and this call returns |

The smallest fix is to give the direct path the ending that the other two have. Doing nothing leaves the reply as the only trace. A held copy per row was ruled out earlier, since one call can refuse hundreds of rows.

## Goals / Non-Goals

- Goal: no refused row of a direct bulk save disappears when the agent drops the reply.
- Not a goal: rows refused by a file import. Its job keeps its own report, and its source file stays.
- Not a goal: a new table, state or error code.

## Decisions

**1. One entry, written where a direct save settles.** `_settle_committed` sees each returned result. When `unapplied` is present, it keeps one row with the failure that `_incomplete_save` builds. No new kind of entry.

**2. What the entry holds.**

| Mode | Rows kept | Collection guard |
|---|---|---|
| `skip`, some rows saved | only the rows that `unapplied` names | the reply's `after_container_hash` |
| `abort`, or nothing saved | every row that `unapplied` names, which is all but the unchanged ones | the hash that the call sent |

The other arguments stay as sent. Positions and row outcomes are renumbered to the kept rows, so that a position in the entry always names a row in the entry. Keeping the whole call after a `skip` would insert each saved row without a complete natural key a second time.

**3. Redeem.** A redeem sends the kept rows with the caller's overrides. When it is partly refused again, the same entry keeps only the rows still unsaved, renumbered, with the new guard. This differs from today's partial redeem, which keeps the full input: for rows without a natural key, that input would insert the saved ones again. The narrowing and the end of the redeem are one transaction. If the process dies between the commit and that transaction, the sweep reads the call's terminal and narrows by its `unapplied`. When no terminal says which rows were saved, the entry becomes read-first and is never sent again by itself.

**4. Closing.** Only by the rule of `whole_landing` and `carries`.

- A later bulk save closes the entry when it saved every row that the entry holds.
- A corrected row is recognised by its complete natural key. Its other values may differ, because the correction is the point.
- A row without a complete natural key closes only through the redeem. A row refused because a key field is missing or wrong is such a row. It is never guessed.
- A later save that holds some of the rows changes nothing.
- A single append of one of the rows changes nothing either. The entry then stays open until the redeem or a dismissal.

**5. Changed collection.** The guard is the whole collection's hash, so any later save to it makes the redeem refuse as changed and write nothing. The refusal shows the current hash, and the agent sends the redeem again with it. This is the existing rule for a kept bulk save.

**6. Reply.** The reply keeps its row outcomes and gains the one kept reference and one sentence: how many rows are kept and that a redeem finishes them. When the entry could not be kept, because a limit is reached or the input is too large, it says so in the existing `not_kept` words.

**7. What keeps nothing.** A preview, a validation, an authority refusal and a delegated session, as today. A call that refuses as a whole raises, and `keep_exit` keeps it already.

**8. Privacy.** The entry holds only what this caller sent, in this caller's scope, and the outcomes that its own reply showed.

## Risks / Trade-offs

- More open entries: at most one per bulk call. Identical calls share one row, as for other refusals.
- An agent that corrects rows by single appends leaves the entry open. The notice then names a save that is in fact done, until someone dismisses it.
- The write adds one intake transaction to a bulk save that refused rows, and none to one that saved them all.

## Proof

Each test fails before the change:

1. `skip` with one good row and three refused ones: one entry with three rows; the good row is not in it.
2. `abort` with the same rows: nothing saved; the entry holds all four.
3. A redeem that is partly refused again: one entry with the remaining rows; the saved ones appear once in the collection.
4. Two rows without a natural key, one of them refused: after the redeem, neither is there twice. The same with a process that dies before the entry narrows.
5. A later bulk save with corrected values and the same keys closes the entry; one with some of the rows leaves it open.
6. A caller with limited fields sees no name or value that its own reply did not show.
7. At the limit: the reply says that the rows were not kept.
8. An ordinary bulk save that saves every row writes no entry.

Then one real agent per case, three times: it receives a partly refused bulk save, and the next daily review must lead to the missing rows.

## Undo

Revert the patch. Entries written by it are ordinary `SAVE_INCOMPLETE` rows that the earlier release reads.
