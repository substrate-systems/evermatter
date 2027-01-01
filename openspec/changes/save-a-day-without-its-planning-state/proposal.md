# Save a day without the planning state that does not fit

## Why

A person names something to do and its day. The agent adds a plan item with the title, the day, and a planning state: the status `planned`, the commitment `committed`, a horizon. Planning has rules for that state. A planned item needs a horizon outside the inbox, and a committed item outside the inbox needs a parent. A horizon such as `now` does not exist. So the add is refused, and an agent that stops there loses the day.

The title and the day were right. The state is often the agent's own guess.

## What Changes

- An add that holds a title and a day is saved when only its status, commitment or horizon refuses it, or the parent that a committed item lacks. The values that do not fit are left out, and the item is a plain item with its day.
- The server leaves out the smallest set with which Planning's own checks pass. Of two equal sets it leaves out the horizon before the status, and the status before the commitment. It holds no list of values for this.
- The reply says in one sentence what was left out and what it would need.
- The check that refuses a save before it queues gives the same answer as the save.
- A save that waited in the queue, or landed after the caller left on "Not confirmed yet", has no reply that the person hears. So it is listed as incomplete, with its input and the same sentence.

## Limit

The server cannot tell a guess from a value that the person stated. "This week" without a parent item loses its horizon too. The sentence names each value, so the agent can ask or add the parent.

## Not in this change

- **An update, a triage and a curation step** are refused as before. The item already stands, or a person approves the exact values.
- **Any other wrong value** is refused as before: a date, a kind, a field, a reference, a parent that does not exist, and an item without a day.
- **A status that the registry does not hold, or holds as finished**, is never left out. Without it, a finished thing would be stored as still to do.

## Impact

- `src/evermatter/planning.py`, `src/evermatter/plan_memory.py` and the reply in `src/evermatter/mutation_terminal.py`.
- No stored data, setting or tool argument changes. An item that the rule saved is an ordinary item, so a return to the release before needs no step.
