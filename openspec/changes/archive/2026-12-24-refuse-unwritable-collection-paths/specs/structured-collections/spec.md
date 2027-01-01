## ADDED Requirements

### Requirement: A new collection's paths can hold its files

Before any write, a create and its validation SHALL refuse, with `INVALID_COLLECTION_PATH`, a manifest path or a `storage.source` with a folder name that the write path refuses on the serving machine, or that a later call reads as another path. The error SHALL say which of the two it is, its part and the character at fault, if one is. A name that only another platform refuses SHALL be accepted.

A collection that already has such a path SHALL still be read and changed as any other.

#### Scenario: The folder name holds a colon

- **WHEN** a caller creates a collection in a folder named `Read: ings`
- **THEN** the call returns `INVALID_COLLECTION_PATH`, names `Read: ings` and the colon, and writes nothing

#### Scenario: Only another platform refuses the name

- **WHEN** a caller on Linux creates a collection in a folder named `What did I eat?`
- **THEN** the collection is created and its files are written

### Requirement: The service does not try a file that can never be written

A publication pass SHALL leave out a pending view file that can never be written, because the write path refuses a folder name in its path, and log each such collection once. `inspect` SHALL report `VIEW_PATH_REFUSED` with the part, the character and what to do, and `doctor` SHALL warn with the collection's path. `inspect` SHALL report `PROJECTION_PENDING` only for the other pending files.

`inspect` SHALL take both diagnostics only from files that its caller may learn about.

#### Scenario: An earlier release made such a collection

- **WHEN** a store holds a collection in a folder named `Read: ings` and a row is appended to it and to another collection
- **THEN** both appends commit and the other collection's files are written
- **AND** the service does not try to write files in `Read: ings`, and `inspect` and `doctor` name the folder and the colon

#### Scenario: Another file waits for its own reason

- **WHEN** one file can never be written and another collection's file cannot be written yet
- **THEN** each later pass tries only the other file

#### Scenario: The file belongs to a withheld row

- **WHEN** a restricted caller inspects a collection whose only such file is that of a row withheld from it
- **THEN** the answer holds neither diagnostic for that file
