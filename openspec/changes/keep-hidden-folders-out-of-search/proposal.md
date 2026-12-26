# Keep hidden folders out of search

## Why

A tool can leave a copy of a page in a dot-named folder, for example `Skills/.tool-backups/old-skill/SKILL.md`. Search returns that copy beside the real skill, the copy counts as a skill, and the id backfill plans to stamp it.

The cause is that the readers disagree about a dot-named folder. The search walks skip folders by a fixed list of names and enter every other one. The store owns no page in a dot-named folder, and the directory listing hides it unless asked. In store mode the corpus is the stored pages and a walk of the files that the store does not own, so a tool's backup folder lands in the gap.

One kind of dot-named folder must stay searchable. `.<page>.parts` holds the further parts of a long extraction, and `automatic-media-processing` requires that search finds their text.

## What changes

- One rule in `vault.py` decides whether a reader enters a dot-named folder: only a part folder, `.<page>.parts`, is entered. The rule reads the form of the name. It adds no list of names, and the lists that exist stay for the names without a dot.
- Every reader that feeds an index uses it, in file mode and in store mode: the search walks, the vault walk, the page and identity census, the path checks for file events and writes, the reference scan, the id backfill, and the read engine's walk of loose files.
- Search refuses a row of a hidden folder at once. In file mode the next reconcile removes it, although the file has not changed. In store mode two passes share the work: the file watcher's sweep, at start and at each interval, removes the store's rows (words, page list, units, identities and graph), and the reconcile operation removes the vectors.
- The files stay where they are. Listing a folder and opening a file by its path work as before.

## Decisions

- **By form, not by owner.** A marker inside the folder would prove who made it, but then each check of a deleted path would need the disk. So a tool's folder that is itself named `.<something>.parts` is still searched.
- **Evermatter's other dot-named folders hold no searchable text.** Trash, staging, write batches, receipts and the settings folder are working state. The rule leaves all of them out.
- **A dot-named file in an ordinary folder is unchanged.** It is still searched.
- **Custody walks are unchanged.** The integrity check, the backup and the media originals still cover files in hidden folders, because they look after files and answer no search.
- **The working-set index is unchanged.** It keeps leaving out part folders too, which `attachment-source-ingestion` requires.

## Capabilities

### Modified capabilities

- `live-index-freshness` gains the rule, its effect on file events, and the removal of rows that the rule no longer admits. This capability already owns the scopes that the indexes walk, the handling of file events, and reconcile. `corpus-activation` only counts coverage of an existing corpus, and `command-surface` only describes how commands are exposed, so neither fits.

## Impact

A page that a person keeps in a dot-named folder leaves search. The remedy is to move it to a folder without the dot. Obsidian does not show such folders either.

No stored data changes form, and no index needs a rebuild. A vault without foreign dot-named folders sees no difference.
