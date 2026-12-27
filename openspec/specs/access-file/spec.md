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

### Requirement: An entry holds its folder whatever the registries name
In the `root` layout, where a note area or a home is a top folder, an entry `Notes/<X>/...` SHALL hold both `Notes/<X>/...` and `<X>/...`, whether or not a registry names `<X>` as an area or a home. An `<X>` that is a name of the product's own SHALL be the exception: `Notes/Sources` holds nothing in `Sources/`. So no change of a registry takes a page of the folder out of the entry. In the `nested` layout an entry SHALL hold the place as written.

#### Scenario: A tool adds or removes the home of a closed folder
- **WHEN** the file says `excluded: [Notes/Diary]`, and a registry then gains or loses a home with the folder `Notes/Diary`
- **THEN** the pages below `Notes/Diary/` and below `Diary/` are excluded, before and after

#### Scenario: An index from before both places counted
- **WHEN** a `root` vault has an entry `Notes/Diary`, or a relayout moved a vault with an entry to `root`
- **THEN** the file's identity differs from the one that the earlier release gave it, and each other vault keeps its identity

### Requirement: An entry holds a page at its old place
In a `root` vault that holds a relayout record, a page below the former managed folder SHALL have the strictest tier of its own path and of each place that its path without that folder can mean, so `Notes/<X>/...` counts as `<X>/...` too. No registry SHALL have a say in it, also when a home has the name of that folder. In a vault without such a record, the folder SHALL be an ordinary one.

#### Scenario: A home gets the name of the former managed folder
- **WHEN** the file says `excluded: [Notes/Diary]`, a relayout moved the vault to `root`, and a registry then gains a home with the folder `Notes/Knowledge Base`
- **THEN** a page below `Knowledge Base/Notes/Diary/` is excluded, before and after

#### Scenario: The home of a closed folder goes
- **WHEN** the file says `readonly: [Diary]`, a relayout moved the vault to `root`, and the home with the folder `Notes/Diary` is removed
- **THEN** a page below `Knowledge Base/Notes/Diary/` is read-only, before and after

### Requirement: A fault in the access file opens nothing that was closed
Whatever `_access.yaml` says beyond entries of `readonly` and `excluded` SHALL be a fault, an unknown key, an entry that names no folder and an entry with a YAML tag other than `!!str` included. While the file has a fault, the system SHALL keep closed each folder that either the rules in force before or a readable entry of the file closes, also after a restart. With no earlier rules, the readable entries SHALL apply alone.

#### Scenario: A slip while editing
- **WHEN** a file that hides a folder is saved with YAML that does not parse, or with `exclude:` in place of `excluded:`
- **THEN** the folder stays hidden, before and after a restart of the service

#### Scenario: One slip after another
- **WHEN** a file with an unknown key hides a folder, and is then saved with YAML that does not parse
- **THEN** the folder stays hidden

#### Scenario: One bad entry beside good ones
- **WHEN** a vault with no earlier rules has a file with one entry that cannot be read
- **THEN** the other entries of both tiers apply

#### Scenario: An entry has a tag
- **WHEN** an entry has a YAML tag in front of a folder's name, such as `!!bool Diary`
- **THEN** the folder is closed, the owner hears of the fault, and every call still answers

#### Scenario: The file is corrected
- **WHEN** the file has no fault again
- **THEN** its rules alone apply on the next call

### Requirement: An access file that cannot be opened hides pages, not rules
A file that exists and cannot be opened, a link whose target is gone included, SHALL leave the rules in force before in force. With no earlier rules it SHALL hide every page.

#### Scenario: The file's permissions are lost
- **WHEN** the file cannot be opened and there are no earlier rules
- **THEN** every page is excluded, and the owner's refusals say why

### Requirement: A tool adds to the access file and a person opens a folder
Over MCP and REST, the system SHALL let a tool add an entry to `_access.yaml`. It SHALL refuse a new text that has a fault, or that no longer excludes or protects all that the rules in force exclude and protect. It SHALL refuse to move or delete the file and to put anything else in its place or where its link leads. The refusal SHALL say that a person opens a folder by hand or on the command line, and SHALL quote no entry. The command line SHALL keep every operation on the file.

#### Scenario: A tool closes one more folder
- **WHEN** the owner's assistant saves the file with every entry that it has and a new one under `excluded:`
- **THEN** the file changes, and both folders are excluded

#### Scenario: A tool saves the file without an entry
- **WHEN** a call saves a text that leaves out an entry, names only a folder inside it, or moves it from `excluded:` to `readonly:`
- **THEN** the call is refused, and the file keeps its bytes

#### Scenario: A tool names the folder around an entry
- **WHEN** the file has `excluded: [Sources/Diary]` and a call saves `excluded: [Sources]`
- **THEN** the file changes, because `Sources/Diary` stays excluded

#### Scenario: A tool moves the file away
- **WHEN** a call moves, deletes or restores the file, or deletes the folder that holds the file that `_access.yaml` links to
- **THEN** the call is refused, and the file stays where it is

#### Scenario: A person opens a folder
- **WHEN** a person takes an entry out by hand or on the command line
- **THEN** the folder is open from the next call

### Requirement: A tool leaves an access file that can be read
Over MCP and REST, the system SHALL refuse a new text of `_access.yaml` that a later read could not take: one that is longer than 64 KiB, that repeats a part by a YAML alias, or that holds lists far inside each other.

#### Scenario: A tool saves a text that a later read could not take
- **WHEN** a call saves a text that keeps every entry and adds one with a YAML tag, or that is longer than 64 KiB
- **THEN** the call is refused, in a Cloud cell too, and the file keeps its bytes

### Requirement: The owner of a Cloud cell opens a folder through their tools
In a Cloud cell, where the owner has no file to edit by hand and no command line, the system SHALL let the owner's tools save a text that opens a folder, and a refusal there SHALL say so. Every other refusal SHALL stay for the owner of a cell, and every refusal for each other caller.

#### Scenario: The owner of a Cloud cell opens a folder
- **WHEN** the owner's assistant saves the file without an entry in a Cloud cell
- **THEN** the folder is open from the next call, while the same text from another caller is refused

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
