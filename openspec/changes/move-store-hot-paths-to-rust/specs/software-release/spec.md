## ADDED Requirements

### Requirement: A release with native code qualifies every companion wheel

A release with the native companion distribution SHALL publish its wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. Each wheel SHALL carry the main distribution's version and the licence notices of the code that it links statically. Python qualification SHALL bind each wheel's hash and attestation. A missing or unattested companion wheel SHALL fail Python qualification for that release.

#### Scenario: A missing companion wheel fails qualification

- **WHEN** release recovery finds the main distribution and five of the six companion wheels
- **THEN** Python qualification fails and names the missing platform

### Requirement: The native companion is an optional extra

The main distribution SHALL ship a pure wheel and an sdist that need no Rust toolchain. It SHALL name the companion only through its `native` extra, never through an environment marker. The managed install SHALL add the extra only when the platform's tags match a published companion wheel, and SHALL NOT build the companion from source.

#### Scenario: A musl Linux host gets the native companion

- **WHEN** the managed install runs on a musl Linux host with a published musllinux companion wheel
- **THEN** it installs the main distribution with the `native` extra from that wheel

#### Scenario: A platform without a companion wheel installs the Python engines

- **WHEN** a user installs the release on a platform with no companion wheel
- **THEN** the main distribution installs from its pure wheel without a Rust toolchain
- **AND** the service serves the Python store engine and the Python admitted ranking
- **AND** status reports that the native companion is missing

### Requirement: Every image runs the qualified companion wheels

Every image target that a release builds SHALL install the companion from that release's qualified wheels for its architecture. An image build SHALL refuse to build the companion from source.

#### Scenario: Each image installs the wheel that qualification bound

- **WHEN** the release builds its lean, ml, cuda and cloud images for each architecture
- **THEN** each image installs the companion wheel whose hash qualification bound
