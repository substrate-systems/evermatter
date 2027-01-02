# Let agents read what is due

## Why

A person asks an agent what is due. `recall_context` answers with exact counts and the few rows that fit its room, and with a small `max_chars` it holds no row at all. `query_plan_items` reads one plan at a time. So an agent that wants the rest has to open each plan, guess its date fields and filter it. The service already reads the whole agenda in one pass, but only a script on REST can ask for it.

## What Changes

- `query_plan_items` takes `due`: one part of the agenda, such as `today` or `overdue`, or `all` for every part that recall counts. Part `open`, the items with no near date, is served when it is asked for by name.
- The reply is a page of the census that `read_agenda` already makes, for the same callers. It has exact counts, a `continuation` while rows are left, and a first sentence that the agent can repeat.
- Each row holds the collection and the id that `edit_plan_item` takes. The reply names the field in which each collection keeps its state and its dates. So an agent completes or moves a plan item, and moves a row of a dated list, without a second read. The reply does not give the values that close such a row.
- A row of a dated Records collection is on the agenda too, since recall counts it. The reply says that `edit_record` changes it.
- Recall's agenda block names the call for the rows that it does not hold.
- `read_agenda` without arguments answers a script as before. It stays out of every tool list.

## Impact

- `src/evermatter/agenda.py`, `agenda_census.py`, `commands.py`, `public_tools.py`, `openai_tools.py`, `recall_fit.py`, and the read engine's agenda block, which makes the same block as Python.
- The tool list grows by one field. The budget is raised by the measured size.
- No stored data changes. To undo it, revert the change; a caller that still sends `due` is then refused with the name of the unknown field.

## Not in this change

- `due` with one plan. That call is refused and says what to leave out.
- The session-start and prompt hooks. They print the counts and rows that fit, and do not print the call.
- Past-dated rows of a dated Records collection. The agenda never listed them, so `overdue` holds plan items alone. A page that asks for `all` or `overdue` names each such collection and does not call itself complete.
- Plans and records kept in files. The reply names them as not checked, as the census does.
