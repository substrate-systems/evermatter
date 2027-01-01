## The shape

One item stands for the series. It holds the oldest occurrence that is still open, and closing that one moves it on. No list of future dates is stored.

| Field | Type | Holds |
|---|---|---|
| the item's day (`window_end`, or the plan's `due` field) | date | The day of the open occurrence, as today |
| `due_time` | string `HH:MM` | The time on the clock |
| `time_zone` | string, IANA name | Sent, or filled from the person's time zone setting |
| `repeat` | string | The rule, `FREQ=WEEKLY;BYDAY=TU` |
| `occurrence` | string, `2027-03-02` or `2027-03-02T19:00` | What the rule gave the open occurrence. Kept by Evermatter |
| `last_close` | object of strings: `occurrence`, `status`, `at`, and `unmarked_from` if any | The last close. Kept by Evermatter |

An example. Today is Tuesday 2 March, and "Bins out" repeats every Tuesday at 19:00.

1. The agent reads what is due, and the row says `occurrence: 2027-03-02T19:00`.
2. The person says that it is done. The agent sends `status="completed"`. The reply: "Done for Tue 2 March. Next: Tue 9 March, 19:00."
3. "Next week they come on Wednesday." The agent sends `window_end: 2027-03-10` with `occurrence: 2027-03-09`.
4. After that one, the next is Tuesday 16 March. The rule counts from `occurrence`, not from the moved day.

## Decisions

1. **The rule is an iCalendar RRULE, without its exceptions.** Models and calendars already write this form, and a library (`python-dateutil`) computes it. A smaller set of our own needs its own parser and help text, and soon lacks "the last working day of the month". The exceptions (`EXDATE`, `RDATE`) exist because a calendar stores a whole series at once. Here a skip or a move is a plain write.

   Accepted are `FREQ` from daily to yearly, `INTERVAL`, `BYDAY`, `BYMONTHDAY`, `BYMONTH`, `UNTIL`, `COUNT`, and `BYSETPOS` from -4 to 4 in a monthly rule with plain weekdays. These give the same series when it is counted again from any occurrence. Two times a day are two items. `COUNT` is turned into `UNTIL` when it is sent. A rule that names no day gets it from the item, so `FREQ=WEEKLY` on a Tuesday is stored with `BYDAY=TU`. The first day must fit the rule, which catches a wrong weekday. That check comes first, because the library walks through thousands of years when a rule such as 30 February matches no day.

2. **A closing status closes one occurrence.** Clients already say "done" with a status of class `done` and "not wanted" with one of class `dropped`. Here they mean done or skipped. The item keeps its own status. Clients that do not know the repeat would otherwise end the series unnoticed. The reverse mistake is small: "stop the piano lessons", sent as `cancelled`, skips one lesson, and the reply names the call that ends the series (the status with `repeat: null`).

   The skill teaches `completed` with `lifecycle: archived` for a thing that is done. On a repeating item this closes the occurrence, and the reply says that the item was not archived.

3. **Only the clear close is accepted.** The agent copies `occurrence` from the row, so a right name proves nothing. A close passes when all of these hold:
   - it means the latest occurrence whose day has come, and names it when earlier ones are open;
   - its hour has passed, or no earlier one is open;
   - no other occurrence of the item was closed on the same day.

   | What happened | Refused, because |
   |---|---|
   | A second app reports the same bins after the first | The next occurrence has not come |
   | An old row says 2 March, and 9 March has come | It is not the latest |
   | At 00:20 the person took the pills of 23:00, and the row says today | Today's hour has not passed, and yesterday's is open |

   The refusal opens with the last close, its time and its status, and lists the open occurrences. If the person does mean another one, such as next week's lesson that they cancel, the agent sends `confirm_occurrence` with that day in `changes`. No row ever holds this name, so it cannot be copied. It costs one more call in these cases.

   Earlier occurrences that a close passes over are recorded as unmarked, never as missed, and the reply names them.

4. **An item due today is listed as due today.** The agenda places a repeating item on the latest occurrence whose day has come, and else on the open one. `open_since` names an older open one. So a daily item that nobody closed since Monday is one row in `today`, in recall too, and a weekly one is `overdue` until its next day.

   That day changes without a write. The date index is derived, so the first agenda read of a new day moves the entries of the repeating items before it answers, and `store_meta` holds the day for which that was done. The items and their history do not change. The read engine hands a read back to Python when the index is for another day. If the index cannot be moved, the reply names those plans as not checked.

5. **A move says what it moves.** On a repeating item, a new day or time comes with `occurrence` (this one alone) or with `repeat` (from now on). With neither, it is refused and both calls are named. This covers "remind me at seven" for an existing weekly item. Values sent again unchanged count as no change. An occurrence cannot move to or past the next one.

6. **The item's own history is the log.** Each write already keeps the version before it, with its time and reason, and `plan_memory(action="history")` reads them in pages. `last_close` makes each close readable there. A list on the item would grow without limit. A finished copy per occurrence would break links and fill the plan.

7. **What belongs to one occurrence does not carry over.** A close clears the deferral. It leaves in `results` only the links that the same write added, so the limit of 16 is never reached by time. The text and health describe the item and stay.

8. **The end of a series.** When the last occurrence is done, the item is done. When the last one is skipped, the item stays open without a day or a repeat, and the reply asks for its own status: a course with nine lessons done is not cancelled. A repeat on a closed item is refused unless the same write opens it. A wrong close is undone by `repeat` with the earlier day, and after the last one with an open status too.

9. **The time on the clock is stored, and the instant is computed.** 19:00 stays 19:00 after the clock change. A skipped time reads by the offset before the change, and a repeated one is the first of the two, as RFC 5545 says. The rules are those of the packaged `tzdata`. `store_meta` holds their version, and a new one rebuilds the index of the plans with times.

10. **A time or a repeat needs a single day**, and such an item is a deadline: `today` on its day, `overdue` after it, also when `window_start` holds the same day.

## Existing collections

A plan gets the five new fields with the first write that needs them. Evermatter reads them as its own only when the plan declares all five with these types. A plan with its own free-text `repeat` keeps it, unread. A time cannot be added there, and the refusal names the field and says to put the item in another plan. No status or rule word enters a vocabulary or a list in code: statuses are read by class, and published standards fix the rest.

YAML reads an unquoted `due_time: 19:00` in a hand-edited page as a number. That edit is refused and says to put the time in quotes.

## Left out

- Notifications and lead times. The reminding agent decides when to speak. It needs the owner's full access, as the agenda does today.
- End times, and events of several days.
- "Three days after I last did it", which RRULE cannot say.
- Marking an earlier occurrence after a later one was closed.
- Records collections, and import from and export to calendars.

## What the owner may want otherwise

- A habit keeps the zone it was made in. After a move from Berlin to New York, 09:00 rings at 03:00 until the zone is changed. Times that follow the person are a later step.
- Closing today's occurrence takes an older open one off the agenda. That suits pills. For rent, the agent has to close the older month first, and only the row's `open_since` and the reply tell it so.
