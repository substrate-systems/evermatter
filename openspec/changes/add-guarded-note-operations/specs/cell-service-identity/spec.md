## ADDED Requirements

### Requirement: The cell package carries the upgrade barrier file

The cell package SHALL carry a byte copy of `infra/contracts/upgrade-barriers-v1.json`. A test SHALL keep the copy equal to the source file. Discovery SHALL read the copy once, at composition, and SHALL NOT read it per request.

#### Scenario: The package copy drifts from the source

- **WHEN** a change edits the barrier file and not its package copy
- **THEN** the barrier test fails

### Requirement: Discovery reports the upgrade barriers the release is past

Discovery SHALL report `upgrade_barrier` from the package copy. It SHALL list every entry whose version is at or below the running release's version, with its id, version, scope and kind. When no entry lies at or below the running release, the state SHALL be `observed` with no entries.

#### Scenario: The release is past some barriers

- **WHEN** the barrier file lists two entries below the running release and one above it
- **THEN** discovery lists the two lower entries
- **AND** it does not list the entry above the running release

#### Scenario: A barrier at the running release

- **WHEN** an entry's version equals the running release's version
- **THEN** discovery lists that entry

#### Scenario: No barrier lies at or below the release

- **WHEN** every entry's version is above the running release
- **THEN** discovery reports the state `observed` with no entries

### Requirement: An unreadable barrier report is unknown

Discovery SHALL report the state `unknown` with null entries when the package copy is missing or invalid. It SHALL do so when the running version does not parse as `MAJOR.MINOR.PATCH`. Discovery SHALL NOT report an unknown barrier state as no barrier.

#### Scenario: The running version does not parse

- **WHEN** the running version is a development version that is not `MAJOR.MINOR.PATCH`
- **THEN** discovery reports the state `unknown` with null entries

#### Scenario: The package copy is missing

- **WHEN** the package holds no barrier copy
- **THEN** discovery reports the state `unknown`
- **AND** the rest of discovery answers
