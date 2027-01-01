## Why

A person cannot tell whether something was never saved, was saved and not found, or failed to save. A search cannot settle it: other words hide a thing that was saved. Evermatter logs the confirmed saves with their dates, but no reply lists them by day. So the assistant can only say that it did not find something.

## What Changes

- A new read operation lists what was kept and changed on a day or in a range of days: pages, facts, files and rows. It counts the saves of this app that failed or wait.

Three smaller changes ride along. The list needs each of them, and each changes something outside the list, so each is a change of its own inside this one:

- **The log leaves the counts of two scans.** The overview's list of the largest files and the scan of an adoption (`adopt_vault mode=scan-only`) leave the log of saves and its archives out. The log grows with each save, also one in a closed folder, so its size told of saves that are withheld.
- **A bare date in the log is the owner's day.** The entries of rows and of an import carry the day in the owner's time zone, not the day of the machine. Without a time zone it is the day in UTC.
- **A duplicate merge and its undo write a log entry.** Before, the log did not show that the retained page changed.

Two changes to what the log holds follow from the list as well: a heading carries the full path of its page after `./`, and the entry of a revised Source names the content hashes of the page before and after the revision.

Not in this change: the operation in the tool list for OpenAI's apps. Until that list offers it, ChatGPT and Codex on Evermatter Cloud cannot list the saves of a day, and the call says so. It comes with the remaining tools of that list.

Also not in this change: the fact's words in the sentence after a save (decision 1), a sentence in each search reply about a miss (decision 2), the app that made a save, the words of a fact in the log, a line that says when memory changed an answer, and any wording that names what was not saved.

## Capabilities

### New Capabilities

- `saves-of-a-day`: what was kept and changed in a range of days, for the owner, from the records that exist.

### Modified Capabilities

None.

## Impact

The log reader and writer in `vault.py`, the log entries of `observe_memory.py`, of a saved Source, of an import, of rows and of a duplicate merge, the overview and the scan of an adoption, a new module for the saves of a day and its operation under `inspect_memory`. No new store, no new tool and no change to a stored receipt.

A version before this change that reads a log written by this one finds no page history under the new headings and shows none; it shows no wrong entry. The hash of the tool surface changes.
