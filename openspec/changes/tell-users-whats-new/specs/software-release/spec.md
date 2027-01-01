## MODIFIED Requirements

### Requirement: Every release publishes its own user notes file

Each published release SHALL attach `release-notes.json` in the user notes file format (`schema` 3), which the cell's reader shares. It SHALL hold only that release's notes: at most one entry, with the version, `released_on` (the tag's date) and the notes the generator gives that release. A release with no notes SHALL attach an empty `releases` list, so a missing file always means the notes are missing. The notes come from the tag's tree and the file from the code of the run that builds it.

#### Scenario: Release with notes

- **WHEN** release 1.3.0 contains two new note files
- **THEN** its `release-notes.json` has `schema` 3 and one entry for 1.3.0 with those two notes, newest first, and no other release

#### Scenario: Release without notes

- **WHEN** release 1.3.1 contains no new note file
- **THEN** its `release-notes.json` is `{"schema": 3, "releases": []}`, and the cell's notes reader accepts it

#### Scenario: Notes come from the release's tag tree

- **WHEN** a run builds the file of release 1.3.0 after release 1.4.0 exists and a note of 1.3.0 was edited in 1.4.0
- **THEN** the file holds the note as 1.3.0's tag has it

#### Scenario: A healed file has the schema of the run that heals it

- **WHEN** a schema change has shipped and a run on main builds the file of an older release that lacks it
- **THEN** that file has the new `schema`
- **AND** a run on an older release tag, which has that tag's code, writes the schema of that tag's code
