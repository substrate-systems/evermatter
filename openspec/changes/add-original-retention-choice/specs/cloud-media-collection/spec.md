## MODIFIED Requirements

### Requirement: A reference is released before it retires

The cell SHALL keep an append-only release ledger. Before any reference to a stored name retires, the cell SHALL commit a release row for the name with a full sync. The retiring paths are the forgetting of an original, the drop of an absent version, a replacement, an emptied Trash, an abandoned protection record and a discard. A crash between the release and the unreference SHALL leave the reference in place. A missed release MAY leak storage and SHALL NOT cause a condemnation.

#### Scenario: A crash follows the release

- **WHEN** the cell crashes after it commits a release row and before it removes the reference
- **THEN** the sidecar still holds the reference after restart
- **AND** the release row stays

#### Scenario: A recording is deleted

- **WHEN** an owner deletes a stored recording
- **THEN** the cell commits a release row for its name before the reference retires

#### Scenario: A discard retires a recording

- **WHEN** an owner's discard of a recording completes on a cell
- **THEN** the cell commits a release row for its name before the reference retires
