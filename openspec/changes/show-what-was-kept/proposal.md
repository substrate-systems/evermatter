## Why

A person cannot tell whether something was never saved, was saved and not found, or failed to save. The assistant cannot tell either:

- A search without a hit says "Found no matches." Its warning that this proves nothing stands in another field, which the assistant does not repeat.
- That search never reads the rows of collections, and the sentence does not say so.
- After a saved fact, the sentence names the page and not the fact.
- Evermatter logs each confirmed save of a page or a fact with its time. No reply lists that log by day.

## What Changes

- The sentence after a saved observation quotes it: `Saved in Pottery: "The kiln notes are written the same evening." (personal Evermatter)`.
- The sentence of an empty search says that it proves nothing, and what the search did not read.
- A new read operation gives the saves of a day: pages, facts and files from the log, rows from the store's transactions, and the saves that failed, wait or are not confirmed. It can look for words in them.
- An empty search names that operation as the next step, so that "did you save X?" gets one of three honest answers: the closest match, a save that did not land, or nothing found and where it looked.

Not in this change: the app that made a save, the words of a fact in the log, a line that says when memory changed an answer, and any wording that names what was not saved.

## Capabilities

### New Capabilities

- `saves-of-a-day`: what was saved on a day, for the owner, from the records that exist.

### Modified Capabilities

- `mutation-terminal-contract`: the sentence after a saved observation quotes it.
- `command-surface`: the sentence of an empty search.

## Impact

`mutation_terminal.py`, `page_names.py`, `commands.py`, the read engine's search summary, `read_next_action.py`, a new module for the saves of a day and its operation under `inspect_memory`. No new store, no new tool and no change to a stored receipt.
