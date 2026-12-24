## ADDED Requirements

### Requirement: A new collection's paths can hold its files

Before any write, a create and its validation SHALL refuse, with `INVALID_COLLECTION_PATH`, a manifest path or a `storage.source` that is not a canonical portable relative path, or whose folder can hold no view file. The error SHALL name the path, its part and the character at fault, if one is.

A collection that already has such a path SHALL still be read and changed as any other.

#### Scenario: The folder name holds a colon

- **WHEN** a caller creates a collection in a folder named `Read: ings`
- **THEN** the call returns `INVALID_COLLECTION_PATH`, names `Read: ings` and the colon, and writes nothing

### Requirement: The service stops trying a file that can never be written

A pending view file that can never be written, because of a name in its path, SHALL NOT fail the publication of another file. When only such files are pending, the service SHALL stop trying after the passes that follow a write. `inspect` SHALL then report `VIEW_PATH_REFUSED` with the part, the character and what to do in place of `PROJECTION_PENDING`, and `doctor` SHALL warn with the collection's path.

#### Scenario: An earlier release made such a collection

- **WHEN** a store holds a collection in a folder named `Read: ings` and a row is appended to it and to another collection
- **THEN** both appends commit and the other collection's files are written
- **AND** the service stops trying to write files in `Read: ings`, and `inspect` and `doctor` name the folder and the colon

#### Scenario: A file that this platform can write

- **WHEN** a store on Linux holds a collection in a folder named `A|b`
- **THEN** its files are still written, although a new collection of that name is refused
