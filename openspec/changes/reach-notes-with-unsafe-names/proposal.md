# Proposal

## Why

Evermatter's writers name a new page by its NFKC form, so Evermatter no longer creates a name that holds a character that NFKC turns into one that no file name may hold. Such names still exist in vaults. An older release gave a note titled `Plan：notes`, with a full-width colon, the file name `Plan：notes.md`. An outside editor, a sync tool or the evidence writer can still create one today. The path classifier folds every path to NFKC before it checks the path grammar, and the fold of `：` is `:`, which the grammar refuses as an alternate stream. So every door refuses such a page: a read by path, id or title answers `NOT_FOUND`, search cannot open it, an edit or a move answers `NOT_FOUND`, and a listing leaves the file out without saying so. A migration to a store vault leaves the page out too, because ownership classifies its path as blocked. The page is unreachable, and the owner cannot rename it through Evermatter.

A listing and a migration also leave out, without saying so, a name that the path rules refuse as written, such as a literal colon or a trailing dot or space.

## What Changes

- A file name whose NFKC form the path grammar refuses, where the fold adds no path separator and the NFC form is a valid name, is an ordinary name. Each door finds it in its folder by that NFC form. Reads, search, edits, listings and the store migration then reach the page by its path, id and title.
- Only the name found in the folder opens such a page. A path that a caller spells never opens or creates the NFKC form, so every writer that takes a path, the folder writer included, keeps refusing a new name with such a character. A recovery from the Trash to a path that the caller chooses and a domain pack's part folder refuse it too. A refusal names the safe name to use.
- A guard that decides on the page a door acts on reads it by its name on disk: source custody refuses a move or a delete of a held Source with such a name, and the container-claim check reads such a page in any Unicode spelling. A file move of a stored page with such a name in a store vault is refused.
- A reader that opens a page which a walk, the catalog or the media census found opens it as spelled on disk. So the governed catalog migration, a policy change and the media census carry such a page instead of failing.
- Once such a page is reachable, an ordinary move to a valid name, such as `Plan：notes.md -> Plan plain.md`, works. A move of the page onto its own path gives it its canonical safe name: the new-note name rule (`vault.sanitize_title_filename`) applied to its file name's stem, with the suffix kept, so `Plan：notes.md` becomes `Plan notes.md`. When a page anywhere in the vault, inside the managed folder or not, holds that name as its file name, prior name or title, or a prior claim in the folder holds it, the move numbers it by the vault-wide rule, such as `Plan notes (2).md`, in every layout and filename style. So no link that the caller can see changes target or becomes ambiguous. As for a new page's name, a title on a page withheld from a restricted caller does not count. The move keeps the page id, its history and receipts, rewrites the wikilinks to it, and reports the old and the new name. A move of any page to another path whose name holds such a character is refused, and the refusal names the safe name.
- An append, an overwrite or a supersession of such a page is refused, and the refusal says to move the page onto its own path first. So is a delete whose Trash name the path rules refuse, such as the delete of `Plan：notes.md` or of a folder `Phase ⒈`, whose refusal says to rename the folder on disk. The Trash and the writers would otherwise need the NFKC name, which no file may hold. A store vault, which keeps the name as written, appends to the page. A refusal that no caller can override, such as `APPEND_ONLY` in `Sources/` and `Evidence/`, answers first, for a move to such a name too.
- Evermatter renames no folder. A move onto its own path of a page in a folder named with such a character is refused, and the refusal says to rename the folder on disk or move the page to another folder.
- A listing that leaves out a name the path rules refuse as written says how many entries it left out and why, without naming them, beside any other omission, and on one page of a paged listing. The browse overview warns that names must be renamed. A name that may spell a protected path stays uncounted. A migration and an importer sweep report each such name as an `unsafe-name` skip.
- Add one user note.

## What Does Not Change

- The NFKC name rule for new writes.
- A name whose fold adds a path separator (`／`, `＼`) keeps its partial-listing outcome and its rename-on-disk refusal.
- No page is renamed unless its owner asks. Nothing is deleted.

## Capabilities

### Modified Capabilities

- `vault-file-naming`: an existing name that NFKC makes unsafe stays reachable, a move onto its own path gives it a safe name, a write on such a page names that move, and a listing or a migration counts the names that no door opens. The requirement that reads, edits and deletes resolve one NFKC match now resolves such a name by its NFC form, and the requirement that no existing file is renamed now names the rescue move as the one rename a caller asks for.

## Impact

- `src/evermatter/reserved_paths.py`: the classifier and the folder lookup key such a name by its NFC form, and run the name grammar only where the NFC and NFKC forms differ; a tree walk reports a name the path rules refuse as `REFUSED_NAME`; the store-mode check on a file move decides on such a name as written.
- `src/evermatter/document_containers.py`: the parent-binding read opens such a page by its name on disk, in any Unicode spelling.
- `src/evermatter/source_custody.py`: the custody read before a move or a delete opens such a page, or an NFD spelling of a held Source, by its name on disk.
- `src/evermatter/governance/schema_migration.py`, `governance/catalog_publication.py`, `media_bindings.py`, `index_sync.py`: the catalog migration, the policy projection, the media census and the index removal of an original open a spelling found on disk as it is spelled there.
- `src/evermatter/recover_from_trash.py`, `domain_packs/format.py`: a recovery to a chosen path and a pack's part folder refuse such a name.
- `src/evermatter/replace.py`: a supersession of such a page names the rescue move.
- `src/evermatter/move_file.py`: a move onto its own path renames such a page; any other move to such a name is refused with the safe name, after the custody and append-only rules, in a file vault and a store vault.
- `src/evermatter/title_occupancy.py`: a rename's safe name takes the vault-wide name rule in every layout and filename style, over every page that a bare link resolves over, and the renamed page's own path does not count against it.
- `src/evermatter/vault.py`, `delete_file.py`, `delete_directory.py`, `append_to_file.py`, `create_file.py`, `create_directory.py`: the safe name, the refusal text that names the rescue, and its place after the refusals that no caller can override.
- `src/evermatter/list_directory.py`, `overview.py`: the count of refused names in the listing outcome, and the overview's rename warning.
- `src/evermatter/vault_store/ownership.py`: the `unsafe-name` skip reason.
