## Why

A person cannot tell whether something was never saved, was saved and not found, or failed to save. The replies do not help the assistant to tell them:

- A search nearly always finds something, because it returns the nearest pages. When none of them answers, the assistant says that it knows nothing, or that it was never told. No reply says that a search cannot settle this.
- Evermatter logs the confirmed saves with their dates. No reply lists them by day.

## What Changes

- Every search reply tells the assistant, in `limits`, what to say when no hit answers the question.
- A new read operation lists what was kept and changed on a day or in a range of days: pages, facts, files and rows. It counts the saves of this app that failed or wait.

Not in this change: the fact's words in the sentence after a save (decision 1), the app that made a save, the words of a fact in the log, a line that says when memory changed an answer, and any wording that names what was not saved.

## Capabilities

### New Capabilities

- `saves-of-a-day`: what was kept and changed in a range of days, for the owner, from the records that exist.

### Modified Capabilities

- `command-surface`: what a search reply says for hits that do not answer.

## Impact

`command_surface.py`, the log reader in `vault.py`, the log entry of `observe_memory.py`, a new module for the saves of a day and its operation under `inspect_memory`. No new store, no new tool and no change to a stored receipt.
