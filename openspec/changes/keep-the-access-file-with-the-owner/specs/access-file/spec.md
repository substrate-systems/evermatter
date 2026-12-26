## ADDED Requirements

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
