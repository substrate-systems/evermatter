# Raise what ends before ordinary tasks

## Why

Recall marks up to three dated plan items, so that the assistant names them unasked. Two marks go to the nearest days and one is drawn. In a plan with tasks on most days, a voucher in its last week competes with them and stays unnamed on many days. A task that is late can still be done. A voucher that has ended is gone.

The plan cannot tell the two apart today: an item holds the day to act by as its date, and the last day only as words in its title.

## What Changes

- **One rule for the two days, in every plan.** `window_end` holds the day to act by, and the plan's due field holds the last day. A plan that has no due field gets one, `last_day`, as a put-off adds its own field. A plan that names its own field as the end of an item keeps the day to act by there. When nothing has to be booked first, both days are the same. Today's texts put the day to act by into the due field. They change everywhere.
- **In its week, such an item comes first for the third mark.** Its week is the days around its day to act by, and again the days before its last day. At other times it ranks as today.
- **The agenda says which day is which.** A row of such an item gives the day to act by as `due` and the last day as `ends`. An installed plugin already prints both.
- **Of two things on equally near days, the one that ends comes first.** Vouchers meet at the end of a month.
- **A reply that drops a marked row says it in one line,** with the rule on when to say it.
- **A put-off past the day to act by says so,** and not only one past the last day.

## Impact

- The agenda in Python and in the Rust read engine, with their parity test. The cut for short replies (`recall_fit.py`). The prompt hook, which prints the line for the cut rows. The plan write that adds fields. The shipped plan example. Every text that says where the day to act by goes.
- No new index column and no new manifest key. An earlier release opens the same store.
- Items saved before this change have one day only, so nothing reads that day as a last day. They rank as today until an edit or an extension gives them the second. The reply then names both days, because an older day to act by can stand in the due field.
- An agent with an older copy of the skill writes one day, as today, and gets today's ranking. When it extends an item that has both days, it can write the new day to act by into the due field. The reply names both days then too.
- The census of dated items stays as it is.

It builds on `warn-before-things-end`, which is shipped and is archived first.
