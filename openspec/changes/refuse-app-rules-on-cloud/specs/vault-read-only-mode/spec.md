## ADDED Requirements

### Requirement: A running import waits while the vault is read-only

The remaining rows of a running import are new vault content, not admitted work. While the vault serves read-only, a running import SHALL commit no batch and SHALL keep its state and its checkpoint. It SHALL continue once a process without the mode serves the vault. The wait SHALL NOT move the import's deadline. This SHALL apply to every server, a self-hosted one included.

#### Scenario: The mode begins during an import

- **WHEN** an import runs and the service restarts in read-only mode
- **THEN** no further row is stored and the status still says that the import is running

#### Scenario: The mode ends

- **WHEN** a process without the mode serves the vault again before the import's deadline
- **THEN** the import continues from the same row and completes
