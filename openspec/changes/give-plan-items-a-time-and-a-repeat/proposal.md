# Give plan items a time and a repeat

## Why

A person asks to be reminded to take the bins out every Tuesday at seven in the evening. Evermatter can hold "bins, Tuesday 2 March" and no more. Planning's own date fields (`window_start`, `window_end`, `deferred_until`) hold days, and nothing holds a repeat. A plan can declare a `datetime` field of its own as its `due` date, but that field keeps an instant. It does not say in which zone the time was meant, so an item that belongs to another zone than the person's goes wrong at the next clock change. An agent that reminds people has to keep these facts somewhere else.

## What Changes

- A plan item can hold a time of day in a named time zone: `due_time` and `time_zone`, beside the day that it holds today.
- A plan item can hold `repeat`, a recurrence rule in the iCalendar form, such as `FREQ=WEEKLY;BYDAY=TU`. One item stands for the whole series.
- A closing status on a repeating item closes one occurrence, and the item moves to the next. The reply names both. Where it is not clear which occurrence is meant, the write is refused.
- One occurrence moves with a new day and its `occurrence`, also a later one while an earlier one is open. The series changes with `repeat`.
- What was done, skipped and moved stays readable in the item's history.
- A repeating item that is due today is listed as due today by every reader of the agenda, also when earlier occurrences are still open. It does not take one of recall's two marks for the nearest items.

Evermatter sends no notification. The agent that reminds reads the agenda and does that.

An item without these fields is stored, read, dated and closed as it is today.

## Impact

- The rule and the meaning of a close: a new module, and `planning.py`.
- Every route that writes a plan item: `planning.update` and `planning.triage` for plans kept in files; `collection_store/preview.py`, `record_inputs.py` and `writer.py` for plans in the store; `collection_store/edit_back.py` for an edited page; and the read engine, which hands a write on such an item back to Python.
- The agenda: `collection_store/date_index.py`, `agenda.py`, `agenda_census.py`, `save_audit_child.py`, which makes the index entry of a save again to check it, and the read engine's agenda block.
- The help texts and the planning reference of the skill.
- `python-dateutil` becomes a direct dependency. Today it is installed only through other packages.
- No store schema change and no rewrite of stored items. A plan gains the fields with the first write that needs them.
- The agenda part builds on the changes `let-agents-read-whats-due`, which must land first, and `warn-before-things-end`, which made recall's marks. The requirement on the two nearest marks belongs to that change. Whichever of the two changes is archived second joins the rule for repeating items into it.

To undo it, install the earlier release. Each item then holds the day of its oldest open occurrence, and a closing status closes the whole item, because that release does not know the repeat. Its agenda keeps listing a repeating item on the day where the newer release last placed it, until the item is saved again.
