# access-file Specification

## Purpose

How `_access.yaml`, the file in which an owner hides folders from their assistant or protects them from writes, is read. An owner edits it by hand, so a slip in it must neither open a folder that was closed nor pass without a word to the owner.

## Requirements

### Requirement: An access file entry means what its author wrote
The system SHALL read each entry of `readonly` and `excluded` in `_access.yaml` as the text of a folder path below the managed root. An entry SHALL mean the same with and without the managed folder's name in front, in any letter case. One name in place of a list SHALL be a list of one, the names in a mapping SHALL count like list entries, and a tier that is written twice SHALL hold the entries of both.

#### Scenario: An entry starts with the managed folder's name
- **WHEN** the file says `excluded: [Knowledge Base/Diary]`
- **THEN** every page below `Knowledge Base/Diary/` is excluded, as with `excluded: [Diary]`

#### Scenario: A folder name looks like another type
- **WHEN** an entry is a folder called `No`, `1.10` or `2024-31-12`, without quotes
- **THEN** the pages of that folder are excluded

#### Scenario: The same bytes now hide more
- **WHEN** a file hides pages that an earlier release left open
- **THEN** its identity differs from the one that the earlier release gave it, so no index of that release counts as current

### Requirement: A fault in the access file opens nothing that was closed
Whatever `_access.yaml` says beyond entries of `readonly` and `excluded` SHALL be a fault, an unknown key and an entry that names no folder included. While the file has a fault, the system SHALL keep closed each folder that either the rules in force before or a readable entry of the file closes, also after a restart. With no earlier rules, the readable entries SHALL apply alone.

#### Scenario: A slip while editing
- **WHEN** a file that hides a folder is saved with YAML that does not parse, or with `exclude:` in place of `excluded:`
- **THEN** the folder stays hidden, before and after a restart of the service

#### Scenario: One slip after another
- **WHEN** a file with an unknown key hides a folder, and is then saved with YAML that does not parse
- **THEN** the folder stays hidden

#### Scenario: One bad entry beside good ones
- **WHEN** a vault with no earlier rules has a file with one entry that cannot be read
- **THEN** the other entries of both tiers apply

#### Scenario: The file is corrected
- **WHEN** the file has no fault again
- **THEN** its rules alone apply on the next call

### Requirement: An access file that cannot be opened hides pages, not rules
A file that exists and cannot be opened, a link whose target is gone included, SHALL leave the rules in force before in force. With no earlier rules it SHALL hide every page.

#### Scenario: The file's permissions are lost
- **WHEN** the file cannot be opened and there are no earlier rules
- **THEN** every page is excluded, and the owner's refusals say why

### Requirement: The owner hears that the access file has a fault
While `_access.yaml` has a fault or cannot be opened, each result object and each refusal that the owner's assistant receives over MCP, a media reply excepted, and each successful REST result object, SHALL have an `access_warning` that names the fault and the rules that apply, and `evermatter doctor` SHALL report the same text as a failure that stops no upgrade or restart. The text SHALL quote nothing from the file. No other caller SHALL receive the field.

#### Scenario: The owner searches beside a file with a fault
- **WHEN** the owner's assistant searches while the file does not parse
- **THEN** the result has an `access_warning` that names the line and says which rules apply

#### Scenario: A guest searches beside a file with a fault
- **WHEN** another caller searches at the same time
- **THEN** the result has no `access_warning`

### Requirement: Only a caller without write limits changes the access file
No writable scope or inbox SHALL admit `_access.yaml` as the target of a restricted writer, under any name that a disk can open as that file. The same SHALL hold for a path through that name and for the file that a link in its place leads to. The refusal SHALL be the one for a target outside the writer's scopes. A folder that a restricted writer creates SHALL be admitted like a new page. A caller without write limits SHALL change the file as any other file.

#### Scenario: A writer whose scope covers the managed folder
- **WHEN** that writer deletes, extends, overwrites or moves the access file, or moves another file onto it
- **THEN** the answer is `WRITE_REFUSED: target is unavailable`, and the file keeps its bytes

#### Scenario: Something else in the place of the file
- **WHEN** the vault has no access file, and a restricted writer creates a file or a folder with its name, or anything at a path that leads through that name
- **THEN** the write is refused, and nothing has that name

#### Scenario: A folder from the trash holds a file for that place
- **WHEN** a restricted writer restores a folder, and a file or folder inside would land in the place of the access file or where its link leads
- **THEN** the restore is refused, and nothing is restored

#### Scenario: A folder outside the writer's inbox
- **WHEN** a restricted writer creates a folder where it may not create a page
- **THEN** the write is refused, and no folder is made

#### Scenario: The owner edits the rules
- **WHEN** the owner's assistant extends the access file
- **THEN** the file changes, and its rules hold from the next call

#### Scenario: A page is named after the access file
- **WHEN** a page called `_access.yaml.md` is moved, or describes the access file as its original
- **THEN** the page moves alone, and no move, offload, conversion or check of the originals replaces the access file or takes it off the disk, and an export adds no access file

### Requirement: The owner hears that an entry misses its folder
An entry of `readonly` or `excluded` covers the folder or file with exactly its spelling. When an entry covers nothing and the vault has a folder or file whose name differs from it only in capital letters, the owner SHALL hear that in the way that the owner hears of a fault. The text SHALL give the tier and the place of the entry in the list, and SHALL quote neither the entry nor the folder. The rules that apply SHALL stay as they are.

#### Scenario: An entry in another letter case
- **WHEN** the file says `excluded: [journal]` and the vault has the folder `Journal`
- **THEN** the owner's next result has an `access_warning` that names the first entry under `excluded:`
- **AND** the pages of `Journal` stay open until the entry has the folder's spelling

#### Scenario: An entry for a folder that is not there
- **WHEN** an entry names a folder that the vault does not have in any letter case
- **THEN** no warning is given
