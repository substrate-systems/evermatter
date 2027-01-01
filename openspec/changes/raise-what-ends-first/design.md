# Design

## Which items end

An open plan item ends when it has an end and no start, and its due day is later than that end and not past. The index holds both days already. A task with one date has no such pair. An item with a planned end and a later hard due day counts too: its last day is as real as a voucher's.

## Decisions

1. **The last day is the plan's due day.** The index has a column for it, and `dated.due` is a key that earlier releases read. A new column or a new kind of item would give the same order, and an earlier release could not open the store.
2. **The third mark, not the first.** The two nearest days keep their marks, so what is due today is still named. One voucher in its week is then marked on every day of it. Two share the mark by the day's draw, unless one is among the nearest.
3. **Past the day to act by.** The item is then late but not lost. It keeps its place before other items until its last day has passed. After that it ranks as any past item.
4. **A plan that names its own due field keeps it.** A write to `last_day` is refused there, and the refusal names that field. It follows the rule for a put-off.
5. **The title keeps the last day.** Recall finds an item by its title, and older items have it only there. Nothing reads a day out of a title, because a wrong guess would silence a true one.
6. **One line when the rows are cut.** Today the smallest replies keep only counts, so a small `max_chars` loses the warning. The line names at most three titles, each shortened, with their days. It goes before the counts and is charged to the reply.

## Rejected

- **More marks.** A longer list is named less, and the person meets it in every conversation.
- **Only items that end.** A person with a deadline tomorrow would hear of a voucher next week instead.
- **Ranking by the title's words.** It holds in one language, and a title is not a rule.

## What it costs when it is wrong

A task with a later hard due day takes the third mark from another task for up to a week. The agenda still lists both. The person settles or puts off the item, and the mark moves on.

## Proof

- A simulated month with one and with two tasks on each day: on how many days a voucher in its week is marked, before and after. The bar is every day for one voucher.
- The parity test holds both engines to the same marks.
- The journey "Near its end" on a plan with a task on each day, three draws before and three after.
