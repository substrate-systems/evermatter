## Why

A person cannot tell whether something was never saved, was saved and not found, or failed to save. A search cannot settle it: other words hide a thing that was saved. Evermatter logs the confirmed saves with their dates, but no reply lists them by day. So the assistant can only say that it did not find something.

## What Changes

- A new read operation lists what was kept and changed on a day or in a range of days: pages, facts, files and rows. It counts the saves of this app that failed or wait.

Not in this change: the fact's words in the sentence after a save (decision 1), a sentence in each search reply about a miss (decision 2), the app that made a save, the words of a fact in the log, a line that says when memory changed an answer, and any wording that names what was not saved.

## Capabilities

### New Capabilities

- `saves-of-a-day`: what was kept and changed in a range of days, for the owner, from the records that exist.

### Modified Capabilities

None.

## Impact

The log reader in `vault.py`, the log entry of `observe_memory.py`, a new module for the saves of a day and its operation under `inspect_memory`. No new store, no new tool and no change to a stored receipt.
