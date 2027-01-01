## Context

An open plan item with `window_end` and no `window_start` is a deadline, and so is one with a day in the plan's `due` field. The agenda shows it in `next_days` in the seven days before its date, in `today` on the date, and in `overdue` after it, until its status is one of class `done` or `dropped`. An item whose status `awaits` stands in `waiting`, except on its own day. The owner's session start and every recall carry the agenda. An item needs only a title and a date: kind, status, commitment and horizon have defaults, and an item in the inbox needs no parent.

The date index already holds each plan item's deferral, for plans whose `follow_up` declares `deferred_until`. The dated parts do not read it today.

## The states

| State | In Planning |
|---|---|
| Unused | An open item. Its date is the day to act by. |
| Close to its end | The agenda shows it from the week before the day to act by, and marks it with `raise`. |
| Put off | The item's deferral names a later day. The agenda lists the item without a mark until then. |
| Ended | The last day in the title has passed and the item is still open. It stays in `overdue`. |
| Extension asked | A status with `awaits: true`, shipped as `waiting`. It is marked again when its date is near or past. |
| Extended | The title carries the new last day, the date is the new day to act by, the status is open again, and the text keeps the old day and who gave the extension. |
| Used | A status of class `done`, shipped as `completed`. |
| Not wanted | A status of class `dropped`, shipped as `cancelled`. |

Every state comes from the `planning-values` registry, from a date or from the deferral. "Close to its end" and "ended" are never stored, because Planning changes nothing when time passes, and an extension would make a stored "ended" false.

## Decisions

1. **The date is the day to act by.** The person must do something, and Planning dates what has to be done. For a voucher with "book at least two weeks ahead", that day is two weeks before the last day, and the warning starts three weeks before the end. Many vouchers for an activity need a booking and do not say so. For those the agent picks a day at least two weeks before the end. The shipped rule "Never invent a date" gets this one exception, and its price: the answer and the item's text say that the assistant chose the day. So a later conversation does not claim that the person wanted it.
2. **The title carries the true last day, and the text the time before it.** After the day to act by, the item is `overdue` while the voucher still holds. With the last day in its title, the agent can say what is still possible. The text says "two weeks before the end, as the voucher says", so an extension can keep that time, whatever was put off in between.
3. **The item has no start.** An item with a start and an end stands in `today` on every day between them, and after its end only its title is listed. A ticket for one day is dated on that day.
4. **The words stand in the title.** A recall finds a plan item by its title, kind and tags, not by its text. So the title names the thing in the person's words, says that it is a gift when it is one, and names who gave it.
5. **The server picks what to raise, and the agent follows a mark.** The agenda ranks the items, so the rule stays short and every client raises the same ones. Two marks go to the nearest days, past or ahead, so items that were due weeks ago never silence a voucher in its last days. The third is drawn each day from the other coming items, because a plan with a task on each day would otherwise mark a voucher in its last two days alone. A draw that also took the old tasks would give the voucher one chance in as many as there are, so a past item is drawn only when no other is left. On a day without a mark, the agenda still lists the voucher as far as its rows fit. When the person keeps an item whose day has passed, the agent moves its date to the last day, and the mark follows it.
6. **A put-off is a deferral, not a new date.** One date cannot be the day to act by and also "Friday". The deferral exists, is indexed, and is what agreed items use. Moving the date would not help: the agenda marks an item from the week before its date, so an item put off by a week would be raised again at once.
7. **The item is saved before the picture.** It is the part that warns. When the picture fails after it, the answer and the item's text say so, and any app can read that. When the item fails, the agent corrects and sends it again in the same conversation. A later conversation cannot be trusted with it: a failed save is named for a short time and is then only counted.
8. **An edit of the text reads it first.** An update replaces the whole text of an item. The agent reads the item, and sends the old text with the new line.
9. **The marks cost no row.** The marks and the rule add their own size to the agenda, so the dated rows and the agreed items keep the room that they have without them. The rest of the reply gets that much less. A marked row is the last that the agenda cuts. A person with many old tasks would otherwise never see the voucher in its warning week.
10. **One text for chat apps.** The planning cue in `prominence.py` is the text that an app without the skill reads each time. It names the day to act by, the true last day in the title and the plan's `due` field, and it still sends a booked event to Records.

11. **A put-off gives the plan its field.** No plan made from the shipped example named a field for the day, so the write adds it, as a write already adds the window fields. It adds `deferred_until` and `deferral_note`, and names them in `follow_up`. Every `follow_up` needs an owner field, so the write adds an optional `owner` field too. The field is empty, so it says of no item whose it is, and the question whose items a plan holds stays open as before. Dropping the owner from the rule instead would make plans that no earlier release and no built engine can read. A plan that names its own field for the day keeps it: a write to `deferred_until` is refused there, and the refusal names that field.

## Rejected

- **A kind `time-limited` with a warning time, a new part of the agenda, and a home for such items.** It would add a column to every store, which no earlier release can open again. It gives the same warning as decision 1. It comes back if the journeys fail at the warning step and the traces show that the date to act by is the cause.
- **A longer look ahead for all items.** Thirty days of every dated item would bury today's.
- **New statuses such as `used`.** The registry's classes already carry the meaning, and every plan would then offer them for tasks. A vault can add them.
- **A rule that asks the agent to rank the rows.** It is longer, two clients would rank differently, and it could not read the deferral.
- **A server clock that a test sets.** The assistant that plays a test has the real day in its own instructions, and would argue with the server's. The journeys count every day from the day of the run instead.

## What it costs when it is wrong

A warning that nobody needed is one line with at most three items, once in each new conversation, until the person settles the item or puts it off. A person with many open tasks near their day meets that line often. One answer can settle or put off all of them. A missing warning costs the thing itself. A date that the agent put too early makes the item `overdue` while there is time left, and the title shows it.

## Proof

Five journeys on invented data. Each session is a new conversation, and the days are counted from the day of the run.

1. **Near its end.** The person shows a picture of a voucher that has to be booked within four days, and asks for something else. The picture, the facts and the item are saved. A new conversation finds it by "that climbing gift I got". An unrelated question gets a warning, unasked. The person mentions that they went, and the item is done. The next unrelated question gets no word of it.
2. **Far from its end.** The same voucher ends in four months. The item is dated at least two weeks before the end, and an unrelated question gets no word of it.
3. **Extended.** The seller gives two more months. The date moves with the last day, no unrelated question raises it, and a later conversation gives the new day.
4. **Through the connector.** The warning, the news that it was used, and the silence after that, in an app that has no hook and no skill text.
5. **Put off.** The person asks to hear of the voucher again on a later day. The day goes into the plan, which had no field for it, and the voucher keeps its date. A conversation before that day is silent about it. Another item, whose own put-off day has passed, is raised: a run cannot wait for a day to pass.

Each of the first four runs on the last release and on the change, in turn, three times each. The fifth runs on the change. A failed picture and a failed item are played three times each on the change. Then a person's own two clients play the first journey on the released version, with a new invented voucher that the author of the change did not write.

**Not proven by this:** the calendar entry, because no calendar is connected in any session.
