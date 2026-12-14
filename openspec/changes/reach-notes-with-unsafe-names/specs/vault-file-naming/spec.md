# vault-file-naming Specification Delta

## ADDED Requirements

### Requirement: An existing name that NFKC makes unsafe stays reachable

When the NFKC form of an existing file name breaks the path rules without adding a path separator, such as a full-width colon that folds to a colon, Evermatter SHALL find the file by the name's NFC form. It SHALL read, find, edit and list the page by its path, id and title, in a file vault and a store vault, and a migration to a store vault SHALL carry it. No writer SHALL create such a name.

#### Scenario: An older page named with a full-width colon is reached by every route

- **GIVEN** a file vault that holds a page `Plan：notes.md` titled `Plan：notes`
- **WHEN** an agent reads it by its path, its id and its title, searches for its words, edits it and lists its folder
- **THEN** each read returns the page, the search finds it, the edit lands in `Plan：notes.md`, and the listing names it
- **AND** no file named `Plan notes.md` appears

#### Scenario: A migration carries the page into the store

- **GIVEN** a file vault that holds a page `Plan：notes.md`
- **WHEN** the vault migrates to a store vault
- **THEN** the store holds the page at `Plan：notes.md`
- **AND** a read and a listing in the store vault return it

#### Scenario: A writer still refuses a new name with such a character

- **WHEN** a caller creates a file at a new path whose name holds a full-width colon
- **THEN** the write is refused
- **AND** no file with that name or its NFKC form appears

### Requirement: Moving such a page onto its own path gives it a safe name

A move onto its own path, of a page whose name NFKC makes unsafe, SHALL give the page the name that a new note of its title gets. The move SHALL keep the page id, rewrite the wikilinks to the page, and report both names. A target that another page holds SHALL refuse the move with `DEST_EXISTS`. A move to another path whose name holds such a character SHALL be refused with `INVALID_PATH` that names the safe name.

#### Scenario: The move renames the page and keeps its links

- **GIVEN** a page `Plan：notes.md` and a page that links to it with `[[Plan：notes]]`
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the page is named `Plan notes.md` and keeps its id, its title and its body
- **AND** the reply reports `Plan：notes.md -> Plan notes.md`
- **AND** the link reads `[[Plan notes]]`

#### Scenario: A taken safe name refuses the move

- **GIVEN** a page `Plan：notes.md` and another page `Plan notes.md`
- **WHEN** a caller moves `Plan：notes.md` onto its own path
- **THEN** the move is refused with `DEST_EXISTS`
- **AND** both pages keep their bytes

#### Scenario: A move to a new name with such a character is refused

- **WHEN** a caller moves a page to `Rollout：plan.md`
- **THEN** the move is refused with `INVALID_PATH`
- **AND** the refusal names `Rollout plan.md`
