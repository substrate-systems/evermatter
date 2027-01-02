## ADDED Requirements

### Requirement: A start puts missing shipped files back in a known vault

Before a service start checks its folder, it SHALL put back the missing shipped schema files that it could not go on without. It SHALL do so only on file storage, and only when this machine has a completed state record for the folder and the folder holds one of its lists: `index.md`, `log.md` or `Sources/index.md`. It SHALL change no file that is there, and SHALL name the files in the service log. Otherwise the start SHALL go on to its ordinary check.

#### Scenario: The shipped folder was removed

- **WHEN** `.exomem/schema/` is missing from a file-storage vault that still has its lists and that this machine has a completed state record for, and the service starts
- **THEN** the shipped files are written again and the service starts
- **AND** the log names the files

#### Scenario: The single store

- **WHEN** `.exomem/schema/` is missing from a vault in the single store, and the service starts
- **THEN** the start writes nothing and is refused as before
- **AND** its log names `evermatter init --force`, which writes the files again

#### Scenario: A folder that lost its content

- **WHEN** this machine has a completed state record for the folder, but only an empty `Knowledge Base` folder, or one with the settings alone, is left in it
- **THEN** the start writes nothing in it and is refused as before

#### Scenario: A folder that is no vault

- **WHEN** the configured folder has no state record and no shipped files
- **THEN** the start writes nothing in it and is refused as before

### Requirement: Set-up starts a vault in a folder without pages

Where the managed folder is there and holds no page, `evermatter setup` SHALL add the pages of a new vault, so that the first save finds the lists it needs. It SHALL write only files that are not there, also behind a linked folder. Where the folder holds a page, set-up SHALL add no list. Where this machine has a completed state record for the folder, set-up SHALL write nothing in it, and SHALL say how to bring the pages back and how to start a new vault.

#### Scenario: A person made the folder by hand

- **WHEN** a person makes an empty `Knowledge Base` folder and runs `evermatter setup` on it
- **THEN** the index, the log and the index of sources are there
- **AND** the first save is written

#### Scenario: A sync has brought some pages

- **WHEN** the folder holds a page and none of the lists
- **THEN** set-up adds no list, and the page stays as it is

#### Scenario: A linked folder holds the owner's own list

- **WHEN** `Sources` in an otherwise empty folder is a link to a folder with its own `index.md`, and a person runs set-up
- **THEN** that page keeps its text

#### Scenario: The drive of a known vault is away

- **WHEN** this machine has a completed state record for the folder, and the folder is empty
- **THEN** set-up writes nothing in it and names the drive, the sync and `evermatter init --force`

### Requirement: A forced overlay keeps the owner's settings

`evermatter init --force` SHALL NOT replace a file that exists in the schema overlay folder `_Schema/`, on file storage and in the single store. It SHALL add each shipped file that is missing from the folder.

#### Scenario: The owner has a list of projects

- **WHEN** the owner runs `evermatter init --force` on a vault with an edited `_Schema/project-keys.yaml`
- **THEN** the file keeps its text
