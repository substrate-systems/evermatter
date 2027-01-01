# Give plan items a time and a repeat

## Why

A person asks to be reminded to take the bins out every Tuesday at seven in the evening. Evermatter can hold "bins, Tuesday 2 March" and no more. Planning's own date fields (`window_start`, `window_end`, `deferred_until`) hold days. A plan can declare a `datetime` field of its own as its `due` date, but that field keeps an instant and not the time zone, so nothing can say which instant is seven in the evening next week. No field holds a repeat. An agent that reminds people has to keep both somewhere else.

## What Changes

- A plan item can hold a time of day in a named time zone: `due_time` and `time_zone`, beside the day that it holds today.
- A plan item can hold `repeat`, a recurrence rule in the iCalendar form, such as `FREQ=WEEKLY;BYDAY=TU`. The item's own day and time are always those of its open occurrence.
- A closing status on a repeating item closes the open occurrence. The item stays open and moves to the next one. The reply names both.
- A new day or time moves the open occurrence alone. A new `repeat` changes the series.
- What was done, skipped and moved stays readable in the item's history.
- A row of the agenda says that it repeats, which occurrence is open, and when the next one comes.

Evermatter sends no notification. The agent that reminds reads the agenda and does that.

An item without these fields is stored, read, dated and closed as it is today.

## Impact

- `src/evermatter/planning.py`, `plan_memory.py`, `agenda_census.py`, `collection_store/date_index.py`, the help texts, the planning reference of the skill, and the read engine, which hands a write on such an item back to Python.
- `python-dateutil` becomes a direct dependency. Today it is installed only through other packages.
- No store schema change and no rewrite of stored items. A plan gains the fields with the first write that needs them.
- The agenda part builds on the change `let-agents-read-whats-due`, which must land first.

To undo it, install the earlier release. Each item then shows the day of its open occurrence. One thing differs there: a closing status closes the whole item, because that release does not know the repeat.
