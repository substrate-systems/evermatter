## ADDED Requirements

### Requirement: A start puts missing shipped files back in a known vault

Before a service start checks its folder, it SHALL put back the shipped schema files that are missing when the start could not go on without them. It SHALL do so only when this machine's completed state record for the folder proves that the folder is a vault. It SHALL leave each file that is there as it is, and SHALL write a line to the service log that names the files.

Without such a record, or when the files cannot be written, the start SHALL go on to its ordinary check.

#### Scenario: The shipped folder was removed

- **WHEN** `.exomem/schema/` is missing from a vault that this machine has a completed state record for, and the service starts
- **THEN** the shipped files are written again and the service starts
- **AND** the log names the files

#### Scenario: A folder that is no vault

- **WHEN** the configured folder has no state record and no shipped files
- **THEN** the start writes nothing in it and is refused as before

### Requirement: A forced overlay keeps the owner's settings

`evermatter init --force` SHALL NOT replace a file that exists in the schema overlay folder `_Schema/`, on file storage and in the single store. It SHALL add each shipped file that is missing from the folder.

#### Scenario: The owner has a list of projects

- **WHEN** the owner runs `evermatter init --force` on a vault with an edited `_Schema/project-keys.yaml`
- **THEN** the file keeps its text
