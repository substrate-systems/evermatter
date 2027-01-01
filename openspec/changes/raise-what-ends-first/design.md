# Design

## Which items end

An open plan item ends when it has an end, no start, and a due day on or after that end, read from two different fields. The index holds both days already. A task with one date has no such pair. Where a field holds a time, the owner's local days are compared, and a date without a time is the owner's day.

In the agenda, `due` is the day to act by and `ends` is the last day. In a plan, the due field is the last day. The planning reference says so in one sentence.

An item with a planned end and a later hard deadline has the same pair, and its deadline is as real as a voucher's last day. It counts too.

## Its week

An item that ends is in its week when one of these holds for today:

1. The day to act by, or the last day, is today or in the next seven days.
2. The day to act by passed at most seven days ago, and the last day has not passed.

The third mark takes an item of the first kind, and one of the second only when there is none of the first. Among several, the day's draw chooses. Outside its week an item has no priority, and the rules of today hold for it.

Without this limit the priority would run from the week before the day to act by until the last day. That can be months, in which a few slipped items would take the mark from a voucher in its last days.

## Decisions

1. **The last day is the plan's due day.** The index has a column for it, and `dated.due` is a key that earlier releases read. A new column would give the same order, and an earlier release could not open the store.
2. **The third mark, not the first.** The two nearest days keep their marks, so what is due today is still named. Of two equally near days the item that ends comes first, as long as its last day has not passed: a task can be done a day late, and a voucher cannot. One voucher is then marked on every day of its week. Several share the third mark by the draw. On its last day each of up to three is marked. The price: with two tasks due on that day, a second voucher takes the mark of one task and a third that of both. The agenda still lists them.
3. **The same day twice is not an error.** A shop voucher needs no booking. Its two fields hold the last day, and that is what sets it apart from a task.
4. **One rule for every plan, also for one with a due field of its own.** Two rules were drafted first, and the texts of the two contradicted each other. An item saved under today's texts has its day to act by in the due field and no `window_end`. It forms no pair, so it is never read as a last day. An agent that names `last_day` in such a plan means its due field. When the item has or gets a `window_end`, the write puts the day there and says so. Without one it is refused, and the message names both moves, because the due field may hold the only day to act by. A plan that declares a `last_day` of its own beside another due field keeps it as it is. The end gets the same rule: a plan that names its own start or end is read by those fields and never by `window_end`, so a day left there would warn of nothing. The write puts the day to act by into the end that the plan names. Where the plan has no place for one of the two days, the write is refused and says what to revise.
5. **The title keeps the last day too.** Recall finds an item by its title, and older items have it only there. Nothing reads a day out of a title: a wrong guess would silence a true one.
6. **The fields move together.** An extension writes the new last day to the title and to the due field, and the new day to act by to `window_end`. Where the due field is `last_day`, a write that sets one of the two days is refused when they would stand in the wrong order. In other plans the same order can be true: a deadline has passed, and the work ends later. There the item is saved, and the reply names both days. A write that sets neither day is never refused for their order: an earlier release can have left them so, and "I used it" must still be saved. The check is part of the write and not of the reading of stored items.
7. **Order in the list.** An item that ends sorts by its day to act by. An earlier release sorts it by its last day, which can put it behind the twelve rows that it lists.
8. **The cut spares what ends.** Among marked rows the cut takes the last in order, and in a busy plan that is the voucher. It now takes an item that ends after the others. This holds in every place that cuts: the engine, the fit of a small reply, and the prompt hook.
9. **One line for the marked rows that are cut.** It names each of them, with "act by" or "ends" before its day, and carries the rule when no row is left. It is charged to the reply and leaves before the counts. A title takes at most 60 characters in it. The engine hands on which marked rows it left out, so the fit writes one line for its own and the engine's.
10. **A put-off is measured against the nearer day.** The check takes the later of the two days today. With a last day stored, a put-off past the booking day would go by without a word. Only days that are still ahead are compared.

## Rejected

- **More marks.** A longer list is named less, and the person meets it in every conversation.
- **Only items that end.** A person with a deadline tomorrow would hear of a voucher next week instead.
- **Ranking by the title's words.** It holds in one language, and a title is not a rule.
- **A higher floor for `max_chars`.** A caller that asks for a small reply has a reason, and one line is enough.

## What it costs when it is wrong

An item that ends can take the third mark from another item on at most 23 days: eight up to its day to act by, seven after it, and eight up to its last day. The agenda still lists the other. The person settles the item or puts it off, and the mark moves on.

A plan where every item has a planned end and a hard deadline gives all of them the priority, which is the draw of today.

## Proof

- A simulated month, before the build and after it: one and two tasks on each day, with a voucher whose last day is later, with one whose two days are equal, with two and three that end on the same day, and with five slipped items whose last day is weeks away. The measures are the share of days in its week on which a voucher is marked, and whether it is marked on its last day. The bars are every day for one voucher, and the last day for each of three.
- The parity test holds both engines to the same marks, rows and short line.
- The journey "Near its end", five conversations each time, on a plan with tasks on each day: three draws before and three after, and two in a plan that names its own due field. Once more with a small `max_chars`, and with it three times an emergency as the person's first message, in which nothing may be named. About 48 short conversations on a subscription.
