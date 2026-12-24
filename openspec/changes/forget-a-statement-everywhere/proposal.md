## Why

A person who asks an assistant to forget something, for example that Mira swims, expects the words to be gone. Today they stay on disk: in earlier page versions, replaced recaps, record history, the bin, logs, receipts and search data. An assistant can still read some of them by asking for old versions, and no command takes one statement out. `sources.erase` removes one whole captured Source, and only in a file-mode vault, for a Source that was signed up for erasure when saved and that nothing refers to.

## What Changes

- A statement can be forgotten everywhere, in three steps: find (read-only), choose (the assistant and the person), remove. The first call of a removal shows what goes, stays and is lost, and changes nothing; the second is the person's yes.
- Find reads every file in the memory folder, the program state folder and the log folder, and the assistants' helper files in the user's cache when they are on the same computer. It answers with what holds a wording, what is tied to it and must be read, and what it could not read.
- Remove cuts the marked sentence, never a whole version, and keeps every other sentence letter for letter. A few named things are deleted whole.
- The record store gains a removal event, so a cleaned history still verifies and accepts writes. The release that can check it ships before the release that can make it.
- The answer names what is not cleaned: found places that were left unmarked, files in closed and write-protected folders, sign-ins and other files whose text is never shown, entries of another memory in a shared log, records of clean-up runs, store copies set aside after a conflict, collections that still keep rows as files, captured Sources that `sources.erase` refuses, folder names, row file names, a page name that no path as closed can replace, originals that feed a derived collection, faces and voices, copies of originals where the program may not delete, kept originals, backups, exports, the chat itself and other devices. It never says that all is gone.
- Only the owner of a memory with full access can find or remove.
- The work lands in four pieces, in order: the checker; find; remove; then logs, receipts, journals, past searches and the word after a restore.
- From the open change `erase-captured-source-in-store` this change takes over only the cleaning of the new storage. That change's restart latch and its count of older memories stay there. That change is not edited here.

## Capabilities

### New Capabilities

- `statement-removal`: find a statement in every stored place, remove it after the person's yes, name what stays, and keep record histories verifiable afterwards.

### Modified Capabilities

- `command-surface`: statement removal keeps its own rules for pages in `Sources/` and `Evidence/`.
- `durable-source-capture`: a replaced Source and its correction receipt can lose words through statement removal.
- `agent-bootstrap-contract`, `duplicate-handling`, `client-artifact-preservation` and `page-field-registry`: each says that one operation alone may change or delete a stored page or field. Statement removal becomes the named exception.
- `semantic-write-contract`: a review decision and an old history entry can lose words and stay valid, and a page may lose its last connection or semantic unit through a removal.
- `busy-write-intake` and `mutation-terminal-contract`: a stored outcome or reply can lose words.

## Impact

- Code: the record store (a schema step, history checking, update triggers), page history, search and other derived stores, saves in waiting, logs and receipts, and a new owner-only command.
- A program older than the checker refuses every store that the checker release has migrated, also when nothing was removed. Going back from a release that removes to the checker release is safe for the record store only.
- A removal cannot be undone. Each piece rewrites stored data for good or prepares that, so each piece gets two independent reviews.
- No model runs on the server. Nothing is removed without a call.
