## The shape

One item stands for the series. It holds the oldest occurrence that is still open, and closing that one moves it on. Future dates are computed, not stored.

| Field | Type | Holds |
|---|---|---|
| the item's day (`window_end`, or the plan's `due` field) | date | The day of the open occurrence, as today |
| `due_time` | string `HH:MM` | The time on the clock |
| `time_zone` | string, IANA name | Sent, or filled from the person's time zone setting |
| `repeat` | string | The rule, `FREQ=WEEKLY;BYDAY=TU` |
| `occurrence` | string, `2027-03-02` or `2027-03-02T19:00` | What the rule gave the open occurrence. Kept by Evermatter |
| `occurrence_changes` | object: a day of the rule, and its new day (with an hour if the move set one) or the status that closed it | Later occurrences that were moved or closed ahead, at most 16. Kept by Evermatter |
| `last_close` | object of strings: `occurrence`, `status`, `at`, and `unmarked_from` if any | The last close. Kept by Evermatter |

An example. Today is Tuesday 2 March, and "Bins out" repeats every Tuesday at 19:00.

1. The agent reads what is due, and the row says `occurrence: 2027-03-02T19:00`.
2. The person says that it is done. The agent sends `status="completed"`. The reply: "Done for Tue 2 March. Next: Tue 9 March, 19:00."
3. "Next week they come on Wednesday." The agent sends `window_end: 2027-03-10` with `occurrence: 2027-03-09`.
4. After that one, the next is Tuesday 16 March. The rule counts from `occurrence`, not from the moved day.

In step 3 the item still stands on 2 March if nobody closed it. Then the move is kept as `occurrence_changes: {"2027-03-09": "2027-03-10"}`. A cancelled lesson reads `{"2027-03-16": "cancelled"}`.

## Decisions

1. **The rule is an iCalendar RRULE, without its exceptions.** Models and calendars already write this form, and a library (`python-dateutil`) computes it. A smaller set of our own needs its own parser and help text, and soon lacks "the last working day of the month". The exceptions (`EXDATE`, `RDATE`) cannot say why a day was left out. Here a skip or a move is a plain write with a reason.

   Accepted are `FREQ` from daily to yearly, `INTERVAL`, `BYDAY`, `BYMONTHDAY`, `BYMONTH`, `UNTIL`, `COUNT`, and `BYSETPOS` from -4 to 4 in a monthly rule with plain weekdays. These give the same series when counted again from any occurrence. `WKST` is dropped when the interval is one, where it changes nothing; elsewhere only its default, Monday, is accepted. Two times a day are two items. `COUNT` is turned into `UNTIL` when it is sent. A rule that names no day gets it from the item, so `FREQ=WEEKLY` on a Tuesday is stored with `BYDAY=TU`. The first day must fit the rule. This catches a wrong weekday, and a rule such as 30 February, for which the library would search thousands of years.

2. **A closing status closes one occurrence.** Clients already say "done" with a status of class `done` and "not wanted" with one of class `dropped`. Here they mean done or skipped. The item keeps its own status. A client that does not know the repeat would otherwise end the series unnoticed. The reverse mistake is small: "stop the piano lessons", sent as `cancelled`, skips one lesson, and the reply names the call that ends the series (`repeat: null`).

   The skill teaches `completed` with `lifecycle: archived` for a thing that is done. On a repeating item this closes the occurrence, and the reply says that the item was not archived.

3. **Only the clear close is accepted.** The agent copies `occurrence` from the row, so a right name proves nothing. A close passes when all of these hold:
   - it means the latest open occurrence whose day has come, and names it when earlier ones are open;
   - its hour has passed, or no earlier one is open;
   - `last_close` is not of the same day, nor of the last 12 hours while this one's hour is ahead or it has none.

   | What happened | Refused, because |
   |---|---|
   | A second app reports the same bins after the first | The next occurrence has not come |
   | An old row says 2 March, and 9 March has come | It is not the latest |
   | At 00:20 the person took the pills of 23:00, and yesterday's are open | Today's hour is ahead, and an earlier one is open |
   | The same pills were closed at 23:10, and a second app reports them at 00:20 | Today's hour is ahead, and the last close was 70 minutes ago |

   The refusal opens with the last close, its time and its status, and lists the open occurrences. If the person does mean another one, the agent sends `confirm_occurrence` with that day in `changes`. No row ever holds this name, so it cannot be copied. That costs one more call, also when an item without an hour is marked late at night and again the next morning.

   Closing an occurrence that has come passes over the older open ones. They are recorded as unmarked, never as missed, and the reply names them. Closing a later one, such as next week's cancelled lesson, passes over nothing: it is kept in `occurrence_changes`, and today's stays open with its deferral and results. If the lesson is on after all, an open status with its `occurrence` opens it again, and the item's own status stays.

4. **An item due today is listed as due today.** The agenda places a repeating item on the latest open occurrence whose day has come, and else on the open one. `open_since` names an older open one. So a daily item that nobody closed since Monday is one row in `today`, and a weekly one is `overdue` until its next day. Agenda and close read days in the same zone, the person's, so a row in `today` can be closed.

   That day changes without a write. The date index is derived, so the first agenda read of a new day moves the entries of the repeating items before it answers, and `store_meta` holds the day for which that was done. Every save places its entry by that stored day, not by the clock, so the audit of a save finds the same entry. The read engine hands a read back to Python when the index is for another day. If the index cannot be moved, the reply names those plans as not checked.

   Recall marks the two dated items nearest to today to be raised, and one that it draws. A repeating item takes no nearest mark, because two daily habits would hide a voucher that ends tomorrow. It can still be the drawn one. It stays in the count and in `due="today"`, which is what a reminding agent reads.

5. **A move says what it moves.** A new day or time comes with `occurrence` (that one alone) or with `repeat` (from now on). With neither, it is refused and both calls are named.
   - *This one alone.* Any open occurrence can move, also next week's before this week's is closed. It stays between the days of its neighbours, both as the rule gives them and as moved. Older open ones stay open, and the row shows the moved day in `next` until it comes.
   - *From now on.* "From now on at eight" is the same `repeat` with a new `due_time`. Without a day the series stays where it is, and its open occurrences get the new hour. The rule is then checked against `occurrence`, so a moved day is no obstacle. With a day it starts there, and the reply names each open occurrence that this leaves behind.
   - *In an edited page.* A page does not show which unchanged values were meant, so there a new day or time is refused unless the rule changes too. An agent makes that call.

6. **The item's own history is the log.** Each write already keeps the version before it, with its time and reason, and `plan_memory(action="history")` reads them in pages. `last_close` makes each close readable there. A list on the item would grow without limit, and a finished copy per occurrence would fill the plan.

7. **What belongs to one occurrence does not carry over.** A close clears the deferral. It leaves in `results` only the links that the same write added, or its limit of 16 would stop the series. The text and health stay.

8. **The end of a series.** When the last occurrence is done, the item is done. When the last one is skipped, the item stays open without a day or a repeat, and the reply asks for its own status: a course with nine lessons done is not cancelled. A repeat on a closed item is refused unless the same write opens it. A wrong close is undone by the same `repeat` with the earlier day, and after the last one with an open status too.

9. **The time on the clock is stored, and the instant is computed.** 19:00 stays 19:00 after the clock change. Hours that the change skips or repeats read as RFC 5545 says. The rules are those of the packaged `tzdata`; `store_meta` holds its version, and a new one rebuilds the index of the plans with times.

10. **A time or a repeat needs a single day**, and such an item is a deadline: `today` on its day, `overdue` after it, also when `window_start` holds the same day.

## Existing collections

A plan gets the six new fields with the first write that needs them. Evermatter reads them as its own only when the plan declares all six with these types. A plan with its own free-text `repeat` keeps it, unread. A time cannot be added there, and the refusal names the field and says to put the item in another plan. Statuses are read by class, so no list of words enters the code.

YAML reads an unquoted `due_time: 19:00` in a hand-edited page as a number. That edit is refused and says to put the time in quotes.

## Left out

- Notifications and lead times. The reminding agent decides when to speak. It needs the owner's full access, as the agenda does today.
- End times, and events of several days.
- A daily item at 08:00 that a second app reports more than 12 hours after it was closed, and after midnight. It closes the new day's, and the reply names that day.
- "Three days after I last did it", which RRULE cannot say.
- Marking an earlier occurrence after a later one was closed.
- Records collections, and import from and export to calendars.

## What the owner may want otherwise

- Yearly and monthly repeats take no nearest mark either, so recall alone may stay silent about them. A later step could let rare repeats take one.
- A habit keeps the zone it was made in. After a move from Berlin to New York, 09:00 rings at 03:00 until the zone is changed.
- Closing today's occurrence takes an older open one off the agenda. That suits pills. For rent, the agent has to close the older month first, and only `open_since` and the reply tell it so.
