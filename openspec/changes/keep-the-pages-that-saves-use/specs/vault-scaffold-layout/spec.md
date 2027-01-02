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

### Requirement: Set-up starts a vault only where nothing shows one

Before it writes anything, `evermatter setup` SHALL ask whether anything shows that a vault is or was at the path: a state record of this machine, whatever its state; the folder of the shipped files or of the settings; any file or link in `Knowledge Base`, except the files that a system puts in every folder; or a `Knowledge Base` link whose target is away. Where nothing shows one, set-up SHALL start a vault, also in an empty `Knowledge Base` folder that a person made by hand.

#### Scenario: A person made the folder by hand

- **WHEN** a person makes an empty `Knowledge Base` folder and runs `evermatter setup` on the folder above it
- **THEN** set-up starts a vault there, and the first save is written
- **AND** the person's other files stay as they are

### Requirement: Set-up writes nothing where the pages are away

Where something shows a vault on file storage and no page is there, set-up SHALL write nothing and SHALL end as failed. It SHALL name the drive, the sync and the whole command that starts a new vault there.

#### Scenario: The drive of a known vault is away

- **WHEN** this machine has a state record for the path, and the vault's folder is missing, empty, holds an empty `Knowledge Base` folder or a link to a drive that is away
- **THEN** set-up writes nothing, in either layout

#### Scenario: A sync has brought the first files

- **WHEN** a second computer has the shipped files, the settings or another file of the vault, and no page yet
- **THEN** set-up writes nothing

#### Scenario: The person wants to start anew

- **WHEN** the person runs the command that set-up named
- **THEN** a new vault is there, and the first save is written

### Requirement: A command adds only what a vault lacks

`evermatter init --add-missing` SHALL add each file of a new vault that is not there, and SHALL change no file that is, also behind a linked folder. Where this machine holds neither a state record nor a state file for the vault, it SHALL write an empty record. It SHALL move no state file, and SHALL name the command that does. It SHALL be refused in the single store and together with `--force`. It is the command that set-up names.

#### Scenario: The folder holds pages of the person

- **WHEN** `Knowledge Base` holds the person's own `Notes/index.md` and none of the lists, and the person runs the command that set-up named
- **THEN** that page keeps its text, the lists are there, and a source is saved

#### Scenario: Linked folders

- **WHEN** `Sources` and `Notes` are links to folders with their own `index.md`, and the person runs the command
- **THEN** both pages keep their text

#### Scenario: State files of an older version

- **WHEN** the vault holds a state file of an older version and this machine has no state record for it, and a person runs the command
- **THEN** the state file stays where it is, and the output names `evermatter maintain --migrate-state --offline`

### Requirement: Set-up says when every list is missing

Where a folder on file storage holds pages and none of `index.md`, `log.md` and `Sources/index.md`, set-up SHALL add none of them, and SHALL say that a source cannot be saved yet and how to go on.

#### Scenario: The folder holds the person's own notes

- **WHEN** a person runs set-up on a `Knowledge Base` folder with one note of their own and no list
- **THEN** the note stays as it is, no list is added, and the output names the sync and the command

### Requirement: A forced overlay keeps the owner's settings

`evermatter init --force` SHALL NOT replace a file that exists in the schema overlay folder `_Schema/`, on file storage and in the single store. It SHALL add each shipped file that is missing from the folder.

#### Scenario: The owner has a list of projects

- **WHEN** the owner runs `evermatter init --force` on a vault with an edited `_Schema/project-keys.yaml`
- **THEN** the file keeps its text
