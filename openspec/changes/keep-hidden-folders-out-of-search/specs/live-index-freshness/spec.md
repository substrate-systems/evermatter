## ADDED Requirements

### Requirement: Indexes Leave Out Hidden Folders

A dot-named folder is hidden except for an extraction's part folder, `.<page>.parts`. Search, the page index, identities, references, skills and ID backfill SHALL use this rule to leave out files below hidden folders in both modes. The managed folder itself is always admitted. Part folders are admitted like other folders.

#### Scenario: A tool's backup copy of a skill is not searched

- **WHEN** a tool leaves a copy of a skill in `Skills/.tool-backups/old-skill/SKILL.md` and search asks for words that only the copy holds
- **THEN** search returns no page for them, the copy is not listed as a skill, and the id backfill does not plan to change it

#### Scenario: The words of a part page lead to its Source

- **WHEN** the Source page `Harbour Survey.md` lists two parts, `.Harbour Survey.parts/part-02.md` holds the second, and search asks for words that only that part holds
- **THEN** search returns one hit, on `Harbour Survey.md`, with part 2 as its matched passage

#### Scenario: The managed folder starts with a dot

- **WHEN** the configured managed folder is `.brain` and it holds an ordinary page and a copy below a hidden subfolder
- **THEN** search can return the ordinary page and leaves out the copy

### Requirement: Upkeep Leaves Hidden Folders Alone

Audit fixes, reconciliation and media and artifact backfills SHALL leave the files in hidden folders untouched and SHALL create no pages there. Custody walks may still check and copy the original bytes for safekeeping.

#### Scenario: Upkeep runs beside hidden copies

- **WHEN** a hidden folder holds a page needing a fix, an artifact without a page, and a frame picture and its page without a parent video
- **THEN** audit fixes leave the page intact, backfill creates no page there, and reconcile leaves the picture and its page intact

### Requirement: File Events Below A Hidden Folder Index Nothing

A file event or a write below a hidden folder SHALL add no row to the word index, the page list, the units, the identities or the vectors. A media file below a hidden folder SHALL start no media processing. An event below a part folder SHALL be handled like an event in any folder.

#### Scenario: A tool writes into its hidden folder

- **WHEN** one batch of file events holds a new page in `Notes/.tool-backups/` and a new page in a part folder
- **THEN** the page in the part folder is indexed, and no index gets a row for the other

### Requirement: A Save Into A Hidden Folder Says That Search Leaves It Out

When a save or move into a hidden folder succeeds, its reply SHALL say that search leaves the page out and can find it in an ordinary folder. A page in any other folder SHALL NOT get that sentence. An authorized file-mode move out of a hidden folder SHALL work. In store mode a person can move the file in the filesystem and the next import sweep adopts it.

#### Scenario: A page is saved into a hidden folder

- **WHEN** a client creates a page in `Notes/.tool-backups/` and nothing else refuses the save
- **THEN** the page is on the disk, and the reply's warnings say that search does not find it there and does find it in a folder without the dot

#### Scenario: A person moves a page out of a hidden folder

- **WHEN** a file-mode client moves a page from `Notes/.tool-backups/` to an ordinary folder
- **THEN** the page leaves its old path and search can find it at its new path

### Requirement: The Watcher Drops Rows That The Folder Rule Leaves Out

Search and recall MUST NOT return a row that an earlier release indexed for a file below a hidden folder. The file watcher's periodic pass SHALL drop that file's rows from the word index, page list, units, identities, graph and vectors, in both modes, and SHALL leave the file. Until then an id that the copy shares stays ambiguous, and the real page's hit may lack its `ref`. Where no such pass runs, the rows stay, unserved: in file mode until a reconcile, in store mode until the watcher runs.

#### Scenario: Rows from the release before leave

- **WHEN** the indexes of a vault hold rows for a copy in `Notes/.tool-backups/`, and the service starts under this rule with its watcher on
- **THEN** after the watcher's next two periodic passes no index holds a row for the copy, the rows of the part pages stay, and the copy is still on the disk

#### Scenario: A file-mode vault without the watcher's pass

- **WHEN** no watcher pass runs over a file-mode vault whose indexes hold such rows, and reconcile runs
- **THEN** no index holds a row for the copy, and the copy is still on the disk

#### Scenario: A row that waits for the pass is no answer

- **WHEN** the watcher has not yet dropped the rows of a copy in `Notes/.tool-backups/`, and a search or a recall asks for its words
- **THEN** the copy is not returned

## MODIFIED Requirements

### Requirement: Supported Media Events Dispatch Without Entering Text Freshness

The live watcher SHALL separately debounce supported media create/modify events under the governed Knowledge Base, except below a hidden folder, and dispatch them to canonical media reconciliation. Binary paths MUST NOT be passed to Markdown embedding upsert/delete or included in Markdown freshness and inbound-link registries.

#### Scenario: Audio event dispatches media only

- **WHEN** the watcher observes a new `.m4a` under the governed Knowledge Base
- **THEN** it dispatches targeted media reconciliation after the debounce window
- **AND** it does not pass the binary path to text embedding or Markdown freshness handlers

#### Scenario: Unsupported attachment remains ignored

- **WHEN** the watcher observes a non-Markdown attachment outside the supported media registry
- **THEN** neither media processing nor text-index dispatch occurs

#### Scenario: A recording in a hidden folder is left alone

- **WHEN** the watcher observes a new `.m4a` in `Notes/.tool-backups/`
- **THEN** it dispatches no media reconciliation for it
