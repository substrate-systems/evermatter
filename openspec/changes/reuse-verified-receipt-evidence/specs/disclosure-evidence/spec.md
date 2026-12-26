## ADDED Requirements

### Requirement: Receipt verification is reused only for the same bytes

A process MAY reuse its verification of a receipt file only for the same instance, file name and chain end before the file. Except for the marker read below, it SHALL first read the file and match the SHA-256 of its bytes, and SHALL NOT decide reuse from file attributes. A lifecycle, transition or recovery read SHALL refuse a file that holds a record of another instance.

#### Scenario: Damage that keeps the size and times is refused

- **WHEN** the bytes of a verified receipt file change and its size and modification time are restored
- **THEN** the next governed delete or recovery refuses and appends nothing

#### Scenario: A later delete or recovery parses no unchanged file

- **WHEN** a second governed delete or recovery runs in the same process
- **THEN** it reads and hashes each unchanged receipt file and parses none of them again

#### Scenario: A foreign record in a closed file is refused

- **WHEN** a closed file holds a record of another instance and every link and hash still holds
- **THEN** the lifecycle read and the recovery proof refuse

### Requirement: The marker read costs ordinary reads no more than before

The read of lifecycle markers' intents MAY, on POSIX, leave a closed file unread while its device, inode, mode, size, modification time and change time are those under which its bytes verified. On Windows it SHALL NOT decide reuse from file attributes. No other read SHALL accept a file on its attributes.

#### Scenario: A marker read after a verified one

- **WHEN** ordinary reads run while a delete or recovery is pending and no closed receipt file changed
- **THEN** on POSIX the marker read opens none of those files

#### Scenario: A changed closed file with a restored modification time

- **WHEN** the bytes of a closed file change and its size and modification time are restored
- **THEN** on POSIX the marker read reads the file again and withholds every governed path

#### Scenario: Attributes that look unchanged

- **WHEN** the bytes of a closed file change and its attributes read as before
- **THEN** a delete, recovery or drain read still refuses the file

#### Scenario: A file that changes while it is read

- **WHEN** a closed file's attributes differ before and after a read
- **THEN** the next marker read reads that file again

### Requirement: A reused receipt verification hides no record

A lookup by an event id, causation id or manifest digest SHALL find every record that carries it, whether or not the process reused a verification. A record that a reader returns SHALL be its own, so that a change by the caller does not alter a later read.

#### Scenario: A record of any type is found

- **WHEN** a disclosure record carries an id that a later lookup asks for
- **THEN** the lookup finds that record

### Requirement: What is kept of a verified receipt file is small and bounded

A process SHALL keep no receipt record of a verified file, and SHALL keep at most a fixed amount of memory for verified files. Past that amount a walk SHALL keep the files that fit and parse the others on each use.

#### Scenario: A history whose records would exceed the bound

- **WHEN** the records of a history exceed the memory bound and what is kept of it does not
- **THEN** a later marker read parses only the part that changed and a later lookup parses no unchanged file

#### Scenario: A history past the bound

- **WHEN** what is kept of one history exceeds the memory bound
- **THEN** a later read reuses the files that fit and parses the rest

### Requirement: A serving process verifies the receipt history after it starts

A process that serves HTTP SHALL verify the receipt history once in the background after it starts, with the reader of the lookups. It SHALL give way to requests, stop with the service and parse no closed file under the writer lock. A standby SHALL start it only once it serves. A failure SHALL be logged and SHALL NOT change what a later lookup refuses.

#### Scenario: The first delete after a start

- **WHEN** that pass has ended and a governed delete runs
- **THEN** it reads and hashes each unchanged closed file and parses none of them

#### Scenario: A damaged file met by the pass

- **WHEN** a receipt file is damaged before or while the pass reads it
- **THEN** the pass logs one failure and the next governed delete refuses and appends nothing

#### Scenario: A delete beside the pass

- **WHEN** a governed delete runs before the pass ends
- **THEN** it uses the files that the pass verified and reads the rest itself

#### Scenario: The service stops

- **WHEN** the service stops while the pass runs
- **THEN** the pass reads no further file

#### Scenario: A process that does not serve

- **WHEN** a process runs a command or library call without serving HTTP, or is a standby
- **THEN** it starts no such pass
