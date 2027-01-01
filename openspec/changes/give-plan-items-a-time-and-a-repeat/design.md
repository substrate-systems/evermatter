## The shape

A repeating item is one item that always stands on its open occurrence. Closing that occurrence moves the item to the next. The list of future dates is never stored.

| Field | Holds | Written by |
|---|---|---|
| the item's day (`window_end`, or the plan's `due` field) | The day of the open occurrence, as today | The agent |
| `due_time` | `18:30`, a time on the clock | The agent |
| `time_zone` | `Europe/Berlin`, an IANA name | The agent, else filled from the person's time zone setting |
| `repeat` | `FREQ=WEEKLY;BYDAY=TU` | The agent |
| `occurrence` | The day, and the time if any, that the rule gave the open occurrence | Evermatter |
| `last_occurrence` | The occurrence that was closed last, and with which status | Evermatter |

An example, with today being Tuesday 2 March:

1. The item "Bins out" has `window_end: 2027-03-02`, `due_time: 19:00`, `time_zone: Europe/Berlin` and `repeat: FREQ=WEEKLY;BYDAY=TU`.
2. The agent reads what is due and finds the row, dated `2027-03-02T19:00+01:00`.
3. The person says that it is done. The agent sends `status="completed"`, as for any item. The reply: "Done for Tue 2 March. Next: Tue 9 March, 19:00." The item is open and dated 9 March.
4. "Next week they come on Wednesday." The agent sends `window_end: 2027-03-10`. The item is dated 10 March, and `occurrence` still says 9 March.
5. The agent closes that one. The next is Tuesday 16 March, because the rule counts from `occurrence` and not from the moved day.

## Decisions

1. **The rule is an iCalendar RRULE, and its exceptions are not used.** Models and calendars already write this form, and a library (`python-dateutil`) computes it. A smaller set of our own ("every N weeks on these days") needs its own parser, help text and translation for calendars, and soon lacks "the last working day of the month". The exceptions (`EXDATE`, `RDATE`, `RECURRENCE-ID`) exist because a calendar stores the whole series at once. Here one occurrence is open at a time, so a skip or a move is a plain write.

   Accepted: `FREQ` from `DAILY` to `YEARLY`, `INTERVAL`, `BYDAY`, `BYMONTHDAY`, `BYMONTH`, `WKST`, `UNTIL` as a date, and `BYSETPOS` from -4 to 4 in a monthly rule with plain weekdays. Refused: `COUNT`, because its meaning depends on a start that the item no longer holds (the agent sends `UNTIL`), and anything shorter than a day (two times a day are two items).

2. **The open occurrence is the start of the rule.** Without `COUNT`, a rule gives the same series when each occurrence becomes the new start. This was checked against the library on random rules of each accepted kind, with intervals of one to three. So one stored day is enough. The first day must fit the rule, else the write is refused with the nearest days that fit, looked for within a year. That also catches a wrong weekday. The check comes first, because the library walks through thousands of years when a rule such as 30 February matches no day.

3. **A closing status closes the occurrence.** Every client already says "done" with a status of class `done`, and "not wanted" with one of class `dropped`. On a repeating item these mean that this occurrence was done or skipped. The item keeps the status it had. When that one says that the item waits for somebody, the reply says that it still does. The class comes from the `planning-values` registry, so a status that a vault added works too, and no list of outcomes is added. Otherwise each client that does not know the repeat would close the series by accident. The cost is the reverse mistake: "stop the piano lessons", sent as `cancelled`, skips one lesson. Its reply says so and names the call that ends the series: the same status with `repeat: null`. A series that ended unnoticed would be worse.

4. **The agent names the day when it is not clear which one is meant.** Pills were due yesterday and today, and the person says "I took them". When exactly one occurrence has come, the call needs no day. When none or several have come, it is refused with the days to choose from, and the agent sends `occurrence: 2027-03-02` beside the status. Without this rule, a second "done" from another app would close next week's occurrence. It costs one more call in those cases.

   Closing today's leaves yesterday's behind. Evermatter records it as unmarked, never as missed: Planning concludes nothing from time that passed.

5. **The item's own history is the log.** Each write already keeps the values, the time and the reason of the version before it, for good, and `plan_memory(action="history")` reads them in pages. `last_occurrence` makes each close readable there: which occurrence, which status, and from which day on earlier ones stayed unmarked. A list on the item itself would grow without limit. A finished copy per occurrence would need two rows in one write, fill the plan with copies, and break the links of the copied item.

6. **The time on the clock is stored, and the instant is computed.** 19:00 stays 19:00 after the clock change. A time that the change skips reads by the offset before the change, so 02:30 becomes 03:30 that day. A time that occurs twice is the first of the two. Both are the RFC 5545 rules. The rules come from the packaged `tzdata`, as for imports.

7. **The agenda needs no new query.** The date index already compares both days and instants. An item with a time is indexed by its instant, so it stands on the right day for a person in another zone. It stays in `today` until the day ends, as any item due today, and it is overdue from the next day. The index is rebuilt for the plans that hold times when the `tzdata` rules change, by the backfill that exists.

8. **Only the open occurrence is listed.** When Monday's is still open on Tuesday, the row is in `overdue` and its `next` says "Tuesday 09:00". It is not also in `today`, because a row listed twice breaks the counts. So an agent that reminds reads `due="all"`.

9. **A time or a repeat needs a single day.** An item of several days is refused, and the refusal says what to send.

## The vocabulary rule

Nothing is added to a registry, and no status is named in code. Published standards fix the parts of a rule and the zone names.

## Existing collections

A plan gets all five new fields with the first write that sets a time or a repeat, as it gets the window fields today. Evermatter reads them as its own only when the plan declares all five with their types. A plan that already has a field `repeat` with free text keeps it, unread. A time or a repeat cannot be added to such a plan until that field is renamed, and the refusal says so.

The read engine gives a write on an item with these fields back to Python, as it does for areas. It needs no time zone rules and no second rule parser.

A plan that is kept in files takes the same writes. It has no agenda, as today.

## Left out

- Notifications, and a lead time such as "one hour before". The reminding agent decides when to speak.
- A length or an end time. Calendars hold events.
- Times without a zone ("nine, wherever I am").
- "Three days after I last did it." RRULE cannot say it. The agent can set the next day by hand.
- Skipping an occurrence that is not open yet, and marking an earlier one after a later one was closed.
- Records collections. A Record says what happened.
- Import from and export to calendars.

## What it costs when it is wrong

A wrong rule shows at once, because the reply to a new `repeat` names the next two occurrences. A wrong close is undone by sending `repeat` with the earlier day, and the history shows both. A daily item that nobody closes is one overdue row.

A daily item is near its day every day, so recall can take one of its two marks for the nearest dates for it each day. The third mark still goes to another item. Whether repeating items should give way is left to what real use shows.
