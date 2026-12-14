# Design

## Context

`reserved_paths.classify_logical` folds a path to NFKC and then applies the path grammar: no colon, no dot or empty component, no trailing dot or space. Every door gates on that result. A component such as `Plan：notes.md` passes the grammar as written but fails it once folded. Names whose fold adds a path separator already have their own outcome; this design leaves them unchanged.

## Decisions

### D1: Key such a name by its NFC form

`reserved_paths.name_key` maps one file name to the key under which a door finds it in its folder: NFKC, unless the fold adds no separator, the grammar refuses the fold, and the grammar accepts the NFC form. Then the key is the NFC form. `open_spelling` applies `name_key` to each component of a path, and the classifier classifies that spelling when the NFKC spelling is refused.

The check reads two closed rules and no meaning: Unicode normalisation forms and the path grammar's fixed character set. Canonical composition adds no colon, separator, dot or space, so the NFC form never makes a name that the grammar refuses where the original name passed.

The class is every component whose NFKC form the grammar refuses while its NFC form passes, with no new separator. The code derives it from the two rules and lists no character. It holds:

- a character that folds to a colon anywhere in a name, such as `：`, `﹕`, `︓` and `⩴`;
- a character that folds to a final dot, which ends a folder name or an extension-less name in a dot, or makes the whole component a dot component, such as `．`, `﹒`, `․`, `‥`, `…`, `︰`, `︙` and `⒈`. A folder `Phase ⒈` folds to `Phase 1.`.

Whitespace that folds to a trailing space never qualifies: the grammar refuses the NFC form too. A fold that adds a separator, such as `＼`, keeps its own outcome. A Markdown name such as `Plan．md` is not in the class, because its fold `Plan.md` is valid; it keeps the existing NFKC lookup.

A non-physical open of such a path refuses with `UNSAFE_PATH`. Only a lookup of a name found in the folder (`physical=True`) opens the file. So `create_file` and every other writer that takes a path still refuse a new name with such a character, and the refusal names the safe name. The evidence writer names its files by another rule and can still create such a name; that is outside this change.

A delete, an append and an overwrite of such a page refuse with `UNSAFE_PATH`, and the refusal says to move the page onto its own path first. The Trash name is the page's path folded to NFKC, which no file may hold, and an append or an overwrite opens the path as the writers do. Making these work would need a second spelling rule in the Trash and the writers; the rename is one move.

### D2: The rescue is a move onto the page's own path

Once D1 holds, an ordinary move to a valid name works. `files.move` with the same old and new path gives such a page its canonical safe name: `vault.safe_file_name`, the new-note name rule (`sanitize_title_filename`) applied to the file name's stem, with the suffix kept. The move path already keeps the page id, history and receipts, rewrites wikilinks and path mentions, refuses a taken target with `DEST_EXISTS`, and reports both names. The gap was that the move refused its own destination, as the classifier did. A move to another path whose name holds such a character is refused with `INVALID_PATH`, and the refusal names the safe name. In a store vault, which keeps a name as written, the destination name is checked the same way; a destination folder that holds such a character is refused.

Rejected: a new rename operation, or renaming such pages in the name-drift curation batch. Each adds a second rename path with its own receipts and recovery, and the curation batch derives names for every drifted page, so it would rename pages that nobody asked to change.

Rejected: opening the NFKC spelling as a literal name. On Windows the fold `Plan:notes.md` names an alternate data stream of `Plan`, so an open or a create would reach another file.

### D3: A listing and a migration count the names that no door opens

A name that the grammar refuses as written, such as a literal colon or a trailing dot or space, stays closed: it may spell an alias of a protected path. A tree walk reports it as `REFUSED_NAME` (`reserved_paths.omission_code`), and a listing counts such entries in its outcome without naming them; the browse overview adds its rename warning. A name that Windows would read as a protected path, once it drops a trailing dot or space or reads a colon as a stream, is not counted. The rule that already silences such aliases of a fold now covers these names too, so a listing never hints at a protected path. Ownership reports such a file or folder as an `unsafe-name` skip, so the migration report, which only the operator reads, counts it, and an importer sweep never judges the rows below it missing.

### Store importer sweep

The importer sweep walks the vault through ownership, which now classifies a D1 name as ordinary. So a store vault's sweep adopts such a page when an outside editor creates it, and walks into a folder with such a name that it skipped before. This matches a file vault, which already reads such a page after D1. The sweep only adds rows for files that exist, and nothing is deleted.

## Not built

- A literal colon and a trailing dot or space on disk stay closed. A listing counts them; it never names them.
- Preserving evidence keeps a full-width colon in a new file name. The evidence writer applies no NFKC name rule today; that is a separate change.
- A delete, an append or an overwrite of such a page under its kept name.
