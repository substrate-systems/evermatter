# Raise what ends before ordinary tasks

## Why

Recall marks up to three dated plan items, so that the assistant names them unasked. Two marks go to the nearest days and one is drawn. In a plan with tasks on most days, a voucher in its last week competes with them and stays unnamed on many days. A task that is late can still be done. A voucher that has ended is gone.

The plan cannot tell the two apart today: an item holds the day to act by as its date, and the last day only as words in its title.

## What Changes

- **An item that ends keeps its last day in a field, `last_day`.** The plan names the field as its `dated.due`. The day to act by stays in `window_end`. When nothing has to be booked first, both hold the same day.
- **In its week, such an item comes first for the third mark.** Its week is the days around its day to act by, and again the days before its last day. At other times it ranks as today.
- **The agenda says which day is which.** A row of such an item shows `act_by` and `last_day`.
- **A write adds the field to a plan that has no due field,** as a put-off adds its own.
- **A reply with no room for the marked rows keeps one line that names them,** with the rule on when to say it.

## Impact

- The agenda in Python and in the Rust read engine, with their parity test. The cut for short replies (`recall_fit.py`). The plan write that adds fields. The shipped plan example. The planning texts.
- No new index column and no new manifest key. An earlier release opens the same store.
- A plan with a due field of its own keeps its day to act by there, as today, and gets no last day. Its items rank as today.
- Items saved before this change keep their title and get no last day until someone edits them.

It builds on `warn-before-things-end`, which is shipped and is archived first.
