## ADDED Requirements

### Requirement: Indexes Leave Out Hidden Folders

A dot-named folder is hidden, except an extraction's part folder, `.<page>.parts`, and a dot-named video's frame folder, `.<video>.frames`. Search, the page list, identities, references, skills and ID backfill SHALL use this rule to leave out files below hidden folders in both modes. The managed folder's own name SHALL NOT count. Only its path SHALL open a page there, and a link SHALL resolve to it only by that path: its id and its title SHALL do neither.

#### Scenario: A tool's backup copy of a skill is not searched

- **WHEN** a tool leaves a copy of a skill in `Skills/.tool-backups/old-skill/SKILL.md` and search asks for words that only the copy holds
- **THEN** search returns no page for them, the copy is not listed as a skill, and the id backfill does not plan to change it

#### Scenario: The words of a part page lead to its Source

- **WHEN** the Source page `Harbour Survey.md` lists two parts, `.Harbour Survey.parts/part-02.md` holds the second, and search asks for words that only that part holds
- **THEN** search returns one hit, on `Harbour Survey.md`, with part 2 as its matched passage

#### Scenario: The managed folder starts with a dot

- **WHEN** the configured managed folder is `.brain` and it holds an ordinary page and a copy below a hidden subfolder
- **THEN** search can return the ordinary page and leaves out the copy

#### Scenario: A page in a hidden folder is opened

- **WHEN** a page lies in a hidden folder, and no index row of an earlier release is left for it
- **THEN** its path opens it, its id and its title do not, and an audit reports a link to it by title as unresolved

#### Scenario: A link names a page in a hidden folder by its path

- **WHEN** a page is saved with a link by path to a page in a hidden folder, and with a link by path to a file that is not there
- **THEN** the save and an audit report only the link to the missing file

### Requirement: Upkeep Leaves Hidden Folders Alone

Upkeep that searches the vault by itself (audit fixes, reconciliation, media and artifact backfills, start-up media scans) SHALL leave the files in hidden folders untouched and SHALL create no pages there. Eviction SHALL NOT remove an original there.

#### Scenario: Upkeep runs beside hidden copies

- **WHEN** a hidden folder holds a page needing a fix, an artifact without a page, and a frame picture and its page without a parent video
- **THEN** audit fixes leave the page intact, backfill creates no page there, and reconcile leaves the picture and its page intact

### Requirement: Work On A Named File Goes On In A Hidden Folder

Work on a file that a person or a governed page names SHALL go on in a hidden folder as in any other. An original there SHALL be checked and copied to the media store. A damaged or missing one SHALL be restored from its own copy. This restore is the one upkeep write to an original that stays, because it puts back the person's own bytes. Deleting a video with `delete_file` in file mode, or processing it again in either mode, SHALL clear its earlier frames and their pages.

#### Scenario: A damaged original in a hidden folder

- **WHEN** a person saved an original in a hidden folder, its bytes are damaged later, and another stored original holds the same good bytes
- **THEN** the integrity check restores it from that copy

#### Scenario: A video in a hidden folder is deleted

- **WHEN** a file-mode client deletes with `delete_file` a video in a hidden folder, or a video whose own name starts with a dot, and it has frames
- **THEN** its frames and their pages leave with it

#### Scenario: A medium in a hidden folder is processed

- **WHEN** a person saves a recording in a hidden folder, or has a video there processed again
- **THEN** the page of the recording receives its transcript, and the video's new pictures replace the earlier ones
- **AND** no search finds the transcript or the pictures

#### Scenario: An original in a hidden folder has its copy in the media store

- **WHEN** an original in a hidden folder has a verified copy in the media store, and eviction looks for room
- **THEN** the original stays on the disk

### Requirement: File Events Below A Hidden Folder Index Nothing

A file event or a write below a hidden folder SHALL add no row to the word index, the page list, the units, the identities or the vectors. An event for a media file there SHALL start no media processing by itself. An event below a part folder or a dot-named video's frame folder SHALL be handled like an event in any folder.

#### Scenario: A tool writes into its hidden folder

- **WHEN** one batch of file events holds a new page in `Notes/.tool-backups/` and a new page in a part folder
- **THEN** the page in the part folder is indexed, and no index gets a row for the other

### Requirement: A Save Into A Hidden Folder Says That Search Leaves It Out

When a save or move into a hidden folder succeeds, its reply SHALL say that search leaves the page out. It SHALL name `move_file` as the way out only in file mode, where that move works. In store mode it SHALL say that no tool moves the page out, and SHALL name a move in the file system and a save of its text as a new page. A page in any other folder SHALL get no such sentence.

#### Scenario: A page is saved into a hidden folder

- **WHEN** a client creates a page in `Notes/.tool-backups/` and nothing else refuses the save
- **THEN** the page is on the disk, and the reply's warnings say that search does not find it there

#### Scenario: The reply advises only what works

- **WHEN** the same page is saved in a store-mode vault
- **THEN** the reply does not advise `move_file`, and names the two ways that work

### Requirement: A Page Can Be Moved Out Of A Hidden Folder

In file mode an authorized move of a page out of a hidden folder SHALL work. In store mode a person can move the file in the file system, and the next import sweep SHALL adopt it.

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
