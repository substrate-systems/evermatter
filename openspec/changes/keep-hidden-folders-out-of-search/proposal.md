# Keep hidden folders out of search

## Why

A tool can leave a copy of a page in a dot-named folder, for example `Skills/.tool-backups/old-skill/SKILL.md`. Search returns that copy beside the real skill, the copy counts as a skill, and the id backfill plans to stamp it.

The cause is that the readers disagree about a dot-named folder. The search walks skip folders by a fixed list of names and enter every other one. The store owns no page in a dot-named folder, and the directory listing hides it unless asked. In store mode the corpus is the stored pages and a walk of the files that the store does not own, so a tool's backup folder lands in the gap.

One kind of dot-named folder must stay searchable. `.<page>.parts` holds the further parts of a long extraction (`automatic-media-processing`). `find-recall-efficiency` requires that a search for their words returns the Source page, with the part as its matched passage ("A hit on a long Source is one hit with its matched passage").

## What changes

- One rule in `vault.py` decides whether a reader enters a dot-named folder: only a part folder, `.<page>.parts`, is entered. The rule reads the form of the name. It adds no list of names, and the lists that exist stay for the names without a dot.
- Every reader that feeds an index uses it, in file mode and in store mode: the search walks, the vault walk, the page and identity census, the path checks for file events and writes, the reference scan, the id backfill, and the read engine's walk of loose files.
- Search and recall refuse a row of a hidden folder at once, in Python and in the read engine, so a row of the release before is no answer.
- The running service removes those rows itself, in both modes, without an operation. The file watcher's periodic pass asks each index once for paths below a hidden folder, drops what it finds, and stops asking after a pass that finds nothing. No folder is walked for this. In store mode the watcher's comparison with the disk drops the store's own rows, and the same pass drops the vectors, which lie beside the store. Until that pass, an id that such a copy shares stays ambiguous, and the real page's hit may lack its `ref`.
- Where no such pass runs, the rows stay, unserved. That is the case with `EVERMATTER_DISABLE_FILE_WATCHER` set, and in file mode also with `EVERMATTER_DISABLE_EVENT_INDEXES` set. In file mode a reconcile then drops them. In store mode a reconcile drops the vectors, and the store's own rows wait until the watcher runs.
- A successful save or move into a hidden folder says in one sentence that search leaves the page out. In file mode, a person can move that page out with `move_file`. In store mode, the existing ownership boundary requires a filesystem move followed by the import sweep.
- The folder rule starts below the configured managed folder, even when its own name starts with a dot.
- Audit fixes, reconciliation and media and artifact backfills leave the content of hidden folders alone.
- In file mode the watcher no longer sends a media file in a hidden folder to media processing. Before, it queued one whenever an event named it, although the periodic media pass skips every dot-named folder.
- The files stay where they are. Listing a folder and opening a file by its path work as before.

## Decisions

- **By form, not by owner.** A marker inside the folder would prove who made it, but then each check of a deleted path would need the disk. So a tool's folder that is itself named `.<something>.parts` is still searched.
- **Evermatter's other dot-named folders hold no searchable text.** Trash, staging, write batches, receipts and the settings folder are working state. The rule leaves all of them out.
- **A dot-named file in an ordinary folder is unchanged.** It is still searched.
- **Custody walks still cover hidden files.** Backups and integrity checks can preserve and verify their bytes. Automatic fixity repairs leave those files in place.
- **The working-set index is unchanged.** It keeps leaving out part folders too, which `attachment-source-ingestion` requires.

## Capabilities

### Modified capabilities

- `live-index-freshness` gains the rule, its effect on file events and on the reply to a save, and the removal of rows that the rule no longer admits. Its requirement on media events now names hidden folders as the exception. This capability already owns the scopes that the indexes walk, the handling of file events, and reconcile. `corpus-activation` only counts coverage of an existing corpus, and `command-surface` only describes how commands are exposed, so neither fits.

## Impact

A page that a person keeps in a dot-named folder leaves search. The remedy is to move it to a folder without the dot, and the reply to a save says so. Obsidian does not show such folders either.

In file mode a recording, a picture or a document that lands in a hidden folder is no longer transcribed or read by itself. The remedy is the same.

No stored data changes form, and no index needs a rebuild. A vault without foreign dot-named folders sees no difference.
