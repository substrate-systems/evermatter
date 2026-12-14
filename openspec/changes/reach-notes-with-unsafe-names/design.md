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

A non-physical open of such a path refuses with `UNSAFE_PATH`. Only a lookup of a name found in the folder (`physical=True`) opens the file. So `create_file` and every other writer that takes a path still refuse a new name with such a character, and the refusal names the safe name. The folder writer (`files.create` with `kind=dir`) checks the same rule itself, because it opens no file. The evidence writer names its files by another rule and can still create such a name; that is outside this change.

Because the classifier now answers that such a name is ordinary, two kinds of check need their own rule. A check that admits a new path through the classifier alone refuses such a name itself: a recovery to a path that the caller chooses (`UNSAFE_PATH`, naming the safe name) and a domain pack's part folder (`PACK_PART_INVALID`). A recovery to the path that the Trash sidecar records is an undo and keeps the name. A guard that decides on the page a door acts on reads that page by the name found on disk, never through the refusing open, because it answers "not held" on a read error: source custody before a move or a delete (`SOURCE_ERASE_REQUIRED`), and the container-claim check, which so also finds a Mac (NFD) spelling of such a name. The store-mode check on a file move or publish decides on the name as written, so a file move of a stored page with such a name is refused (`VAULT_STORE_WRITER_UNROUTED`). The other guards that read a caller's path refuse or withhold on a read error, so they stay closed.

A reader that opens a path which a walk, a catalog row, a census row or a write found on disk opens that exact spelling (`physical=True`), as the corpus reader does. The open by NFKC refuses such a name and misses a decomposed (NFD) one. Four whole-vault readers turned that miss into a failure of the whole operation: the governed catalog migration (`GOVERNANCE_SCHEMA_MIGRATION_UNAVAILABLE`), the policy projection, which re-reads every catalog item, the media census, and the index removal of an original. The policy projection also maps a path refusal to its own handled error. Source custody looks the name up on disk after a refusal or a miss, so it also holds an NFD spelling of a held Source. Rejected: keeping such names out of the catalog. The catalog would leave the page out without saying so, and its readers would still miss NFD names.

`name_key` runs the grammar only for a name whose NFC and NFKC forms differ, and caches that answer. So a folder lookup never runs the grammar for a decomposed name, and runs it once for a compatibility-character name.

An append, an overwrite and a supersession of such a page refuse with `UNSAFE_PATH`, and the refusal says to move the page onto its own path first: they open the path as the writers do, and a supersession rewrites the old page. A delete refuses so only when the path rules refuse its Trash name, the path folded to NFKC and flattened into one name. That holds for `Plan：notes.md` and for a folder `Phase ⒈`, whose refusal says to rename the folder on disk; a page inside `Phase ⒈` gets the valid Trash name `…Phase 1.__brief.md` and goes to the Trash. Making the refused writes work would need a second spelling rule in the Trash and the writers; the rename is one move. A store vault keeps the name as written and does not open the file, so an append there lands in the page; an overwrite refuses in both modes.

The page doors (delete, append, overwrite, create) raise this refusal after custody, `APPEND_ONLY` and the read-only trees, and before `allow_curated`, so the move that the refusal names does not meet `APPEND_ONLY`. The folder writer checks a new folder's name after the read-only refusal. A folder delete raises it after `CURATED_PROTECTED` and `NOT_EMPTY`, so an override there can still end at this refusal. A move to another path named with such a character first applies the custody and append-only rules, `PROMOTION_REASON_REQUIRED` included, so a move into `Sources/` answers `APPEND_ONLY`. The safe name in its refusal carries no number, and the refusals the move checks later, such as `DEST_EXISTS`, `RESERVED_PATH`, `EPISODE_KIND_RESERVED` or a collection view's, can still answer the retry. A page in `Evidence/` still gets the rename refusal on an append, because `Evidence/` allows appends and a move within itself.

### D2: The rescue is a move onto the page's own path

Once D1 holds, an ordinary move to a valid name works. `files.move` with the same old and new path gives such a page its canonical safe name: `vault.safe_name_parts`, the new-note name rule (`sanitize_title_filename`) applied to the file name's stem, with the suffix kept. `title_occupancy.TitleCheck.unique_page_path` with `rename=True` then numbers that name by the vault-wide rule, in every layout and filename style. Links already reach the page, so the rescue counts the set of pages that a bare link resolves over: a bare link that reaches another page must keep reaching it, not the rescued page and not two pages. That set is every page that the writer snapshot of the link index holds, by its exact stem or its Obsidian file-name key:

- owned pages, `Sources/` and `Evidence/` pages included;
- pages outside the managed folder of a `nested` vault, such as `Reference/` or `Handbooks/`;
- pages in a folder that a `root` vault's layout record leaves unmanaged;
- pages that the writer may not see, because a file name tells the writer only that the name is taken.

A live page whose lineage holds the name as a prior stem counts too, because a bare link reaches it until a live page takes that stem. A live title counts over the same pages, filtered by the writer's view. A file or a prior claim in the folder counts, as for any new page. The page's own name and title do not count. A new page's name keeps its narrower rule: in a `root` vault the owned pages' file names, in a `nested` vault its folder's. So `[[Plan notes]]` keeps reaching the page titled `Plan notes`, `Patterns/Plan notes.md`, `Reference/Plan notes.md` or a page that left `Plan notes.md`, and the rescue takes `Plan notes (2).md`. The checks read the writer snapshot, which a link-bearing write takes too, in a file vault and a store vault: it forks a current resident index, and on a cold cache it builds one from disk once per rescue, as a relocation does. The move path already keeps the page id, history and receipts, rewrites wikilinks and path mentions, and reports both names. The gap was that the move refused its own destination, as the classifier did. A move to another path whose name holds such a character is refused with `INVALID_PATH`, and the refusal names the safe name. In a store vault, which keeps a name as written, the destination name is checked the same way; a destination folder that holds such a character is refused.

Evermatter renames only pages. A move onto its own path of a page whose folder holds such a character refuses with `INVALID_PATH`, naming the folder and the two ways out: rename the folder on disk, or move the page to another folder.

Rejected: a new rename operation, or renaming such pages in the name-drift curation batch. Each adds a second rename path with its own receipts and recovery, and the curation batch derives names for every drifted page, so it would rename pages that nobody asked to change.

Rejected: opening the NFKC spelling as a literal name. On Windows the fold `Plan:notes.md` names an alternate data stream of `Plan`, so an open or a create would reach another file.

### D3: A listing and a migration count the names that no door opens

A name that the grammar refuses as written, such as a literal colon or a trailing dot or space, stays closed: it may spell an alias of a protected path. A tree walk reports it as `REFUSED_NAME` (`reserved_paths.omission_code`), and a listing counts such entries in its outcome without naming them, beside any other omission in the same outcome; the browse overview adds its rename warning. A paged listing counts an entry on the page whose cursor passes it, so the next page never counts it again. A name that Windows would read as a protected path, once it drops a trailing dot or space or reads a colon as a stream, is not counted. The rule that already silences such aliases of a fold now covers these names too, so a listing never hints at a protected path. Ownership reports such a file or folder as an `unsafe-name` skip, so the migration report, which only the operator reads, counts it, and an importer sweep never judges the rows below it missing.

### Store importer sweep

The importer sweep walks the vault through ownership, which now classifies a D1 name as ordinary. So a store vault's sweep adopts such a page when an outside editor creates it, and walks into a folder with such a name that it skipped before. This matches a file vault, which already reads such a page after D1. The sweep only adds rows for files that exist, and nothing is deleted.

## Not built

- A literal colon and a trailing dot or space on disk stay closed. A listing counts them; it never names them.
- Preserving evidence keeps a full-width colon in a new file name. The evidence writer applies no NFKC name rule today; that is a separate change.
- An append, an overwrite or a supersession of such a page under its kept name in a file vault, and a delete whose Trash name the path rules refuse.
- A folder rescue. Evermatter renames no folder; the operator renames such a folder on disk.
- A folder delete in a store vault keeps the store's own outcome; this change checks only the file vault's folder delete.
- A new page's name and an ordinary move can still take a file name or a prior stem that a page outside the folder holds: in a `nested` vault any other folder, in a `root` vault an unmanaged folder. A bare link to that name then becomes ambiguous or changes target without a warning. This is older debt; only the rescue counts every page that a bare link resolves over.
- Markdown files in the managed folder's machinery folders, such as `_archive/` and `_trash/`, do not count. The link index leaves them out, so no Evermatter link resolves to them, but Obsidian lists them, and a bare link that Obsidian resolved to one can then name two files.
- A restricted writer counts only the titles it can see (`writer_link_visibility`), as for a new page's name. Its rescue can take a name that a withheld page's title holds, and that page's bare links then reach the rescued page. Counting withheld titles would tell the writer that they exist. The rescue's number also counts the file names of withheld pages, so a restricted writer's rescue takes a suffix from a fresh identity, as a restricted create does (`restricted_name_suffix`), and never ` (2)`.
- A writer that checks a new path by no name rule at all can still create such a name, as it could before this change, such as the Records manifest path of a new collection. This change closes only the checks that refused such a name through the classifier before; it does not survey the writers that never checked.
- A migration counts a folder whose name the path rules refuse as one `unsafe-name` skip; it does not count the pages inside it one by one.
- A literal colon in a new folder name. The folder writer still creates `Lit:dir`, which a listing then counts as left out. This is older debt: a check on the whole resolved path would also refuse a trailing slash, which callers send today.

## Undo

Reverting this change removes or renames no file. In a file vault, a page with such a name becomes unreachable again, as before this change. In a store vault that migrated such a page after this change, the reverted importer sweep no longer takes that page. What the sweep then does with the page's store row, and with a change that only the store holds, is not verified.
