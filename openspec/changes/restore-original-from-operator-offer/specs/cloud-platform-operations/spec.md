## ADDED Requirements

### Requirement: An operator restores one original without writing into the cell

An operator SHALL restore one original from a backup through an offer Job in the cell's namespace. The Job SHALL write only the cell's fixity kept copy, and SHALL NOT mount the vault. It SHALL take its snapshot, path, kind and expected SHA-256 from a Secret, and SHALL NOT print the path. The procedure SHALL need no exec into the cell, no break-glass identity and no restart.

#### Scenario: The cell keeps serving
- **WHEN** an operator restores a deleted original through the offer Job
- **THEN** the cell answers ready throughout, and within two fixity passes the original reads back with its SHA-256

### Requirement: The offer Job picks the snapshot's bytes by digest

The offer Job SHALL try the snapshot's pool object for the digest before the file at the path. It SHALL write a kept copy only from bytes that hash to the expected SHA-256. When no candidate matches, it SHALL fail and write nothing.

#### Scenario: The snapshot holds a damaged file over a good pool object
- **WHEN** an operator runs the offer Job for a pooled original whose snapshot holds both a damaged file at its path and a good pool object
- **THEN** the Job writes the kept copy from the pool object

#### Scenario: No candidate matches
- **WHEN** neither the pool object nor the file at the path in the snapshot hashes to the expected SHA-256
- **THEN** the Job fails, and the cell's state is unchanged
