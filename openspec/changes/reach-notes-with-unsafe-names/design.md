# Design

## Context

`reserved_paths.classify_logical` folds a path to NFKC and then applies the path grammar: no colon, no dot or empty component, no trailing dot or space. Every door gates on that result. A component such as `Plan：notes.md` passes the grammar as written but fails it once folded. Names whose fold adds a path separator already have their own outcome; this design leaves them unchanged.

## Decisions

### D1: Key such a name by its NFC form

`reserved_paths.name_key` maps one file name to the key under which a door finds it in its folder: NFKC, unless the fold adds no separator, the grammar refuses the fold, and the grammar accepts the NFC form. Then the key is the NFC form. `open_spelling` applies `name_key` to each component of a path, and the classifier classifies that spelling when the NFKC spelling is refused.

The check reads two closed rules and no meaning: Unicode normalisation forms and the path grammar's fixed character set. Canonical composition adds no colon, separator, dot or space, so the NFC form never makes a name that the grammar refuses where the original name passed.

A non-physical open of such a path refuses with `UNSAFE_PATH`. Only a lookup of a name found in the folder (`physical=True`) opens the file. So `create_file` and every other writer still refuse a new name with such a character.

### D2: The rescue is a move onto the page's own path

`files.move` with the same old and new path gives such a page the name that `vault.sanitize_title_filename` gives a new note of its title. The move path already keeps the page id, history and receipts, rewrites wikilinks and path mentions, refuses a taken target with `DEST_EXISTS`, and reports both names. The gap was that the move refused its own destination, as the classifier did. A move to another path whose name holds such a character is refused with `INVALID_PATH`, and the refusal names the safe name. In a store vault, which keeps a name as written, only a destination that holds such a character is checked.

Rejected: a new rename operation, or renaming such pages in the name-drift curation batch. Each adds a second rename path with its own receipts and recovery, and the curation batch derives names for every drifted page, so it would rename pages that nobody asked to change.

Rejected: opening the NFKC spelling as a literal name. On Windows the fold `Plan:notes.md` names an alternate data stream of `Plan`, so an open or a create would reach another file.

## Not built

- A literal colon and a trailing dot or space on disk stay hidden from listings. Showing them could name an alias of a protected path.
- Preserving evidence keeps a full-width colon in a new file name. The evidence writer applies no NFKC name rule today; that is a separate change.
