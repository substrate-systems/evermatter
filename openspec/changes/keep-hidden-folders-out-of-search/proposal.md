# Keep hidden folders out of search

## Why

A tool can leave a copy of a page in a dot-named folder, for example `Skills/.tool-backups/old-skill/SKILL.md`. Search returns that copy beside the real skill, the copy counts as a skill, and the id backfill plans to stamp it.

The cause is that the readers disagree about a dot-named folder. The search walks skip folders by a fixed list of names and enter every other one. The store owns no page in a dot-named folder, and the directory listing hides it unless asked. In store mode the corpus is the stored pages and a walk of the files that the store does not own, so a tool's backup folder lands in the gap.

Two kinds of dot-named folder must stay searchable, because Evermatter writes them. `.<page>.parts` holds the further parts of a long extraction (`automatic-media-processing`). `find-recall-efficiency` requires that a search for their words returns the Source page, with the part as its matched passage ("A hit on a long Source is one hit with its matched passage"). `.<video>.frames` holds the pictures of a video whose own name starts with a dot, with their pages (`video-scene-frames`).

## What changes

- One rule in `vault.py` decides whether a reader enters a dot-named folder: only a part folder, `.<page>.parts`, and the frame folder of a dot-named video, `.<video>.frames`, are entered. The rule reads the form of the name. It adds no list of names, and the lists that exist stay for the names without a dot.
- Every reader that feeds an index uses it, in file mode and in store mode: the search walks, the vault walk, the page and identity census, the path checks for file events and writes, the reference scan, the id backfill, and the read engine's walk of loose files.
- Search and recall refuse a row of a hidden folder at once, in Python and in the read engine, so a row of the release before is no answer.
- The running service removes those rows itself, in both modes, without an operation. The file watcher's periodic pass asks each index once for paths below a hidden folder, drops what it finds, and stops asking after a pass that finds nothing. No folder is walked for this. In store mode the watcher's comparison with the disk drops the store's own rows, and the same pass drops the vectors, which lie beside the store. Until that pass, an id that such a copy shares stays ambiguous, and the real page's hit may lack its `ref`.
- Where no such pass runs, the rows stay, unserved. That is the case with `EVERMATTER_DISABLE_FILE_WATCHER` set, and in file mode also with `EVERMATTER_DISABLE_EVENT_INDEXES` set. In file mode a reconcile then drops them. In store mode a reconcile drops the vectors, and the store's own rows wait until the watcher runs.
- A successful save or move into a hidden folder says that search leaves the page out, and what a person can do about it. In file mode that is `move_file`, which moves such a page out. In store mode no tool does, so the reply names the ways that work there (see Impact).
- The folder rule starts below the configured managed folder, even when its own name starts with a dot.
- Upkeep that searches the vault by itself stays out of hidden folders: audit fixes, reconciliation, the media and artifact backfills, and the start-up scans for media without text or vectors. Work on a file that a person or a governed page names goes on there as today: a saved recording is transcribed, a video deleted with `delete_file` in file mode takes its pictures along, and a video that is processed again replaces them. The media worker and the previews therefore ask whether a file may be processed, apart from whether search may find it. Such a file gets no picture, text or face vectors.
- An original in a hidden folder still gets its copy in the media store and its integrity checks, and a damaged or missing one is still restored from its own copy. Only eviction leaves such an original alone, because it takes the local file away.
- In file mode the watcher no longer sends a media file in a hidden folder to media processing by itself. Before, it queued one whenever an event named it, although the periodic media pass skips every dot-named folder.
- The files stay where they are. Listing a folder and opening a file by its path work as before. Its id and its title no longer open such a page. A link to it by path still works, and a link by title counts as unresolved. No index holds the page, so the check of a link asks the disk about that one path.

## Decisions

- **By form, not by owner.** A marker inside the folder would prove who made it, but then each check of a deleted path would need the disk. So a tool's folder that is itself named `.<something>.parts` or `.<something>.frames` is still searched.
- **Evermatter's other dot-named folders hold no searchable text.** Trash, staging, write batches, receipts and the settings folder are working state. The rule leaves all of them out.
- **A dot-named file in an ordinary folder is unchanged.** It is still searched.
- **Custody still covers hidden originals.** `original-fixity` promises that a kept copy serves every missing or damaged original, and `add-cloud-media-store` that every bound original is copied to the store. Both hold in a hidden folder too, because Evermatter files originals there when a person names such a folder. A restore puts back the person's own bytes. Eviction there would remove a file from a folder that the rest of upkeep leaves alone, so it stays off, and such an original keeps its room on the disk.
- **The generated index pages are unchanged.** They count the pages of hidden folders today, and still do, and `Sources/index.md` can also list a hidden folder as a source type. Leaving those out needs the rule in the disk scan, in the store's counts and in the pending writes together. This is deferred.
- **The working-set index is unchanged.** It keeps leaving out part folders too, which `attachment-source-ingestion` requires.

## Capabilities

### Modified capabilities

- `live-index-freshness` gains the rule, its effect on file events and on the reply to a save, and the removal of rows that the rule no longer admits. Its requirement on media events now names hidden folders as the exception. This capability already owns the scopes that the indexes walk, the handling of file events, and reconcile. `corpus-activation` only counts coverage of an existing corpus, and `command-surface` only describes how commands are exposed, so neither fits.

## Impact

A page that a person keeps in a dot-named folder leaves search. In file mode the remedy is to move it with `move_file`. In store mode no tool moves it yet: move the file in the file system, or, without that access, save its text as a new page. This is deferred. The reply to a save says the same. Obsidian does not show such folders either.

The id and the title of such a page open nothing any more, and an audit reports a link to it by title. Its path still opens it, and a link by path still works: neither a save nor an audit reports one. It no longer counts as a connection: a page whose only link or relation goes there needs a relation review at its next save. In store mode the id of a page that an earlier release indexed works until the next import sweep drops its row.

In file mode a recording, a picture or a document that lands in a hidden folder is no longer transcribed or read by itself. One that a person saves there through Evermatter still is.

No stored data changes form, and no index needs a rebuild. A vault without foreign dot-named folders sees no difference.
