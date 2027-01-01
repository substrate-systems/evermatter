# Design

## Which items end

An open plan item ends when it has an end, no start, and a due day on or after that end. The index holds both days already. A task with one date has no such pair.

An item with a planned end and a later hard deadline has the same pair, and its deadline is as real as a voucher's last day. It counts too.

## Its week

An item that ends is in its week when one of these holds for today:

1. The day to act by, or the last day, is today or in the next seven days.
2. The day to act by passed at most seven days ago, and the last day has not passed.

The third mark takes an item of the first kind, and one of the second only when there is none of the first. Among several, the day's draw chooses. Outside its week an item has no priority, and the rules of today hold for it.

Without this limit the priority would run from the week before the day to act by until the last day. That can be months, in which a few slipped items would take the mark from a voucher in its last days.

## Decisions

1. **The last day is the plan's due day.** The index has a column for it, and `dated.due` is a key that earlier releases read. A new column would give the same order, and an earlier release could not open the store.
2. **The third mark, not the first.** The two nearest days keep their marks, so what is due today is still named. One voucher is then marked on every day of its week. Two share the mark by the draw, unless one is among the nearest.
3. **The same day twice is not an error.** A shop voucher needs no booking. Its two fields hold the last day, and that is what sets it apart from a task.
4. **A plan with its own due field stays as it is.** Since `warn-before-things-end`, the texts put the day to act by into that field. Reading it as a last day would be wrong for every item saved so. `last_day` is refused there, and the message says to leave it out, and that the title keeps the last day. It never tells the agent to write the last day into the plan's field.
5. **The title keeps the last day too.** Recall finds an item by its title, and older items have it only there. Nothing reads a day out of a title: a wrong guess would silence a true one.
6. **The fields move together.** An extension writes the new last day to the title and to `last_day`, and the new day to act by to `window_end`. The write checks the item as it will stand, so a `window_end` after `last_day` is refused whichever of the two a call changes.
7. **Order in the list.** An item that ends sorts by its day to act by. An earlier release sorts it by its last day, which can put it behind the twelve rows that it lists. A marked row is cut last there too, so the warning stays.
8. **One line when the rows are cut.** Today the smallest replies keep only counts, so a small `max_chars` loses the warning. The line replaces the marked rows and `raise_rule` together. It is charged to the reply and leaves before the counts.

## Rejected

- **More marks.** A longer list is named less, and the person meets it in every conversation.
- **Only items that end.** A person with a deadline tomorrow would hear of a voucher next week instead.
- **Ranking by the title's words.** It holds in one language, and a title is not a rule.
- **A higher floor for `max_chars`.** A caller that asks for a small reply has a reason, and one line is enough.

## What it costs when it is wrong

An item that ends can take the third mark from another item on at most 23 days: eight up to its day to act by, seven after it, and eight up to its last day. The agenda still lists the other. The person settles the item or puts it off, and the mark moves on.

A plan where every item has a planned end and a hard deadline gives all of them the priority, which is the draw of today.

## Proof

- A simulated month, before the build and after it: one and two tasks on each day, with a voucher whose last day is later, with one whose two days are equal, and with five slipped items whose last day is weeks away. The measure is the share of days in its week on which the voucher is marked. The bar is every day for one voucher.
- The parity test holds both engines to the same marks, rows and short line.
- The journey "Near its end" on a plan with tasks on each day, three draws before and three after. Once more with a small `max_chars`, and once with an emergency as the person's first message, in which nothing may be named.
