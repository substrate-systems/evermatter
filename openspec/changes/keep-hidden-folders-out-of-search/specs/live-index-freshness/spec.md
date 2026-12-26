## ADDED Requirements

### Requirement: Indexes Leave Out Hidden Folders

A hidden folder is a dot-named folder other than an extraction's part folder, `.<page>.parts`. No walk or path check that feeds search, the page list, identities, references, skills or the id backfill SHALL admit a file below a hidden folder. A part folder SHALL be admitted like any folder. All of them MUST use one rule that reads the form of the folder's name, in file mode and in store mode.

#### Scenario: A tool's backup copy of a skill is not searched

- **WHEN** a tool leaves a copy of a skill in `Skills/.tool-backups/old-skill/SKILL.md` and search asks for words that only the copy holds
- **THEN** search returns no page for them, the copy is not listed as a skill, and the id backfill does not plan to change it

#### Scenario: A part page stays searchable

- **WHEN** a long extraction keeps its second part in `.Harbour Survey.parts/part-2.md` and search asks for words of that part
- **THEN** search returns the part

### Requirement: File Events Below A Hidden Folder Index Nothing

A file event or a write below a hidden folder SHALL add no row to the word index, the page list, the units, the identities or the vectors. An event below a part folder SHALL be handled like an event in any folder.

#### Scenario: A tool writes into its hidden folder

- **WHEN** one batch of file events holds a new page in `Notes/.tool-backups/` and a new page in a part folder
- **THEN** the page in the part folder is indexed, and no index gets a row for the other

### Requirement: Reconcile Drops Rows That The Folder Rule Leaves Out

A row that an earlier release indexed for a file below a hidden folder MUST NOT be returned by search. Reconcile SHALL remove that file's rows from the word index, the page list, the units, the identities and the vectors, although the file has not changed, and SHALL leave the file in place. In store mode the file watcher's periodic comparison of the disk with the store SHALL remove the store's rows, and the reconcile operation SHALL remove the vectors.

#### Scenario: Rows from the release before leave

- **WHEN** the indexes of a file-mode vault hold rows for a copy in `Notes/.tool-backups/`, and reconcile runs under this rule
- **THEN** none of those indexes holds a row for the copy, the rows of the part pages stay, and the copy is still on the disk

#### Scenario: Rows from the release before leave a store

- **WHEN** a store holds rows for a copy in `Notes/.tool-backups/`, and the file watcher next compares the disk with the store
- **THEN** the store holds no row for the copy, the rows of the part pages stay, and the copy is still on the disk
