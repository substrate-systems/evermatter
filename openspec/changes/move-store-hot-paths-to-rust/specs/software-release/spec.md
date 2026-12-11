## ADDED Requirements

### Requirement: A release with native code qualifies every platform wheel

A release with the native companion distribution SHALL publish wheels for manylinux x86_64, manylinux aarch64, win_amd64 and macOS arm64. Each wheel SHALL carry the main distribution's version. Python qualification SHALL bind each platform wheel's hash and attestation. A missing or unattested platform wheel SHALL fail Python qualification for that release.

#### Scenario: A missing platform wheel fails qualification

- **WHEN** release recovery finds the main distribution and three of the four platform wheels
- **THEN** Python qualification fails and names the missing platform

### Requirement: A platform without a native wheel still installs

The main distribution SHALL stay installable from its pure wheel on a platform without a native wheel. There the service SHALL serve the Python store engine and the existing lexical rung.

#### Scenario: A user installs on a platform with no native wheel

- **WHEN** a user installs the release on a platform with no native wheel
- **THEN** the main distribution installs from its pure wheel
- **AND** the service serves the Python store engine and the existing lexical rung

### Requirement: Cloud images run the qualified platform wheel

Each Cloud image SHALL install the release's own platform wheel for its architecture.

#### Scenario: Each image installs the wheel that qualification bound

- **WHEN** the release builds its amd64 and arm64 Cloud images
- **THEN** each image installs the platform wheel whose hash qualification bound
