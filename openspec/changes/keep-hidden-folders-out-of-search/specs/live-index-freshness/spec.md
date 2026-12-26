## ADDED Requirements

### Requirement: Indexes Leave Out Hidden Folders

A hidden folder is a dot-named folder other than an extraction's part folder, `.<page>.parts`. No walk or path check that feeds search, the page list, identities, references, skills or the id backfill SHALL admit a file below a hidden folder. A part folder SHALL be admitted like any folder. All of them MUST use one rule that reads the form of the folder's name, in file mode and in store mode.

#### Scenario: A tool's backup copy of a skill is not searched

- **WHEN** a tool leaves a copy of a skill in `Skills/.tool-backups/old-skill/SKILL.md` and search asks for words that only the copy holds
- **THEN** search returns no page for them, the copy is not listed as a skill, and the id backfill does not plan to change it

#### Scenario: The words of a part page lead to its Source

- **WHEN** the Source page `Harbour Survey.md` lists two parts, `.Harbour Survey.parts/part-02.md` holds the second, and search asks for words that only that part holds
- **THEN** search returns one hit, on `Harbour Survey.md`, with part 2 as its matched passage

### Requirement: File Events Below A Hidden Folder Index Nothing

A file event or a write below a hidden folder SHALL add no row to the word index, the page list, the units, the identities or the vectors. A media file below a hidden folder SHALL start no media processing. An event below a part folder SHALL be handled like an event in any folder.

#### Scenario: A tool writes into its hidden folder

- **WHEN** one batch of file events holds a new page in `Notes/.tool-backups/` and a new page in a part folder
- **THEN** the page in the part folder is indexed, and no index gets a row for the other

### Requirement: A Save Into A Hidden Folder Says That Search Leaves It Out

A save or a move of a page into a hidden folder SHALL succeed. Its reply SHALL say, in one plain sentence among its warnings, that search does not find pages in a hidden folder and that it finds this page in a folder without the dot. The reply for a page in any other folder SHALL NOT carry that sentence.

#### Scenario: A page is saved into a hidden folder

- **WHEN** a client creates a page in `Notes/.tool-backups/`
- **THEN** the page is on the disk, and the reply's warnings say that search does not find it there and does find it in a folder without the dot

### Requirement: The Watcher Drops Rows That The Folder Rule Leaves Out

Search and recall MUST NOT return a row that an earlier release indexed for a file below a hidden folder. The file watcher's own periodic pass SHALL remove that file's rows from the word index, the page list, the units, the identities, the graph and the vectors, in file mode and in store mode, although the file has not changed and nobody runs an operation. It SHALL find the rows by the form of their path, and SHALL leave the file in place.

#### Scenario: Rows from the release before leave

- **WHEN** the indexes of a vault hold rows for a copy in `Notes/.tool-backups/`, and the service starts under this rule
- **THEN** after the watcher's next two periodic passes no index holds a row for the copy, the rows of the part pages stay, and the copy is still on the disk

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
