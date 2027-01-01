# Raise what ends before ordinary tasks

## Why

Recall marks up to three dated plan items, so that the assistant names them unasked. Two marks go to the nearest days and one is drawn. In a plan with a task on most days, a voucher in its last week competes with the tasks and can stay unnamed on a given day. A task that is late can still be done. A voucher that has ended is gone.

The plan cannot tell the two apart today: an item holds the day to act by as its date, and the true last day only as words in its title.

## What Changes

- An item that ends holds its true last day in a field, which the plan names as `dated.due`. The day to act by stays the item's end.
- The third mark goes to such an item when one in its week has no mark yet. It is drawn among them when there are several. Without one, the draw stays as it is.
- A write that sets `last_day` on a plan without the field adds it, as a put-off adds its own field.
- When a reply has no room for the marked rows, it keeps one short line with their titles and days.

## Impact

- The agenda in Python and in the Rust read engine, with their parity test; the plan write that adds fields; the shipped plan example; the planning texts.
- No new index column and no new manifest key. An earlier release opens the same store and ranks as it does today.
- Items saved before this change keep their title and get no last day until someone edits them.
