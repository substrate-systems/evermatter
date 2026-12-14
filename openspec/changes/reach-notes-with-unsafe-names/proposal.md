# Proposal

## Why

Writers now name a new page by its NFKC form, so no new name holds a character that NFKC turns into one that no file name may hold. Older releases did not: a note titled `Plan：notes`, with a full-width colon, got the file name `Plan：notes.md`. The path classifier folds every path to NFKC before it checks the path grammar, and the fold of `：` is `:`, which the grammar refuses as an alternate stream. So every door refuses such a page: a read by path, id or title answers `NOT_FOUND`, search cannot open it, an edit or a move answers `NOT_FOUND`, and a listing leaves the file out without saying so. A migration to a store vault leaves the page out too, because ownership classifies its path as blocked. The page is unreachable, and the owner cannot rename it through Evermatter.

## What Changes

- A file name whose NFKC form the path grammar refuses, where the fold adds no path separator and the NFC form is a valid name, is an ordinary name. Each door finds it in its folder by that NFC form. Reads, search, edits, listings and the store migration then reach the page by its path, id and title.
- Only the name found in the folder opens such a page. A path that a caller spells never opens or creates the NFKC form, so every writer keeps refusing a new name with such a character.
- A move of such a page onto its own path gives it the name that a new note of that title gets (`vault.sanitize_title_filename`). The move keeps the page id, its history and receipts, rewrites the wikilinks to it, and reports the old and the new name. A move of any page to another path whose name holds such a character is refused, and the refusal names the safe name.
- Add one user note.

## What Does Not Change

- The NFKC name rule for new writes.
- A name whose fold adds a path separator (`／`, `＼`) keeps its partial-listing outcome and its rename-on-disk refusal.
- No page is renamed unless its owner asks. Nothing is deleted.

## Capabilities

### Modified Capabilities

- `vault-file-naming`: an existing name that NFKC makes unsafe stays reachable, and a move onto its own path gives it a safe name.

## Impact

- `src/evermatter/reserved_paths.py`: the classifier and the folder lookup key such a name by its NFC form.
- `src/evermatter/document_containers.py`: the parent-binding read opens such a page by its name on disk.
- `src/evermatter/move_file.py`: a move onto its own path renames such a page; any other move to such a name is refused with the safe name.
