## ADDED Requirements

### Requirement: The read model's Rust core ships in an optional companion distribution

The read model's Rust core SHALL ship in a companion distribution, built with maturin as a PyO3 `abi3-py311` wheel. The main distribution SHALL name it as the `native` extra. The main wheel SHALL stay pure, and its sdist SHALL build without a Rust toolchain. The managed install SHALL add the extra only where a published companion wheel matches the platform, and SHALL refuse to build the companion from source. The companion SHALL NOT link a SQLite library.

#### Scenario: A companion build that links SQLite

- **WHEN** a build of the companion links a SQLite library
- **THEN** the build check fails

### Requirement: A missing companion wheel never fails a release

A release SHALL publish the companion wheels that built and SHALL NOT fail when one platform's wheel is missing. A platform without a companion wheel SHALL install the pure distribution and serve from the Python read model. Status SHALL report that no companion exists for the platform.

#### Scenario: A release misses one platform's wheel

- **WHEN** a release cut lacks the companion wheel for one platform
- **THEN** the release publishes
- **AND** that platform's status reports the missing companion and the Python read model

### Requirement: Rust builds run only for changes to the native crates

The pull request tier SHALL build the companion and run its Rust and both-engine tests only when a pull request changes files under `native/`. Every other pull request job SHALL install without the extra and build no Rust.

#### Scenario: A pull request that changes Python only

- **WHEN** a pull request changes no file under `native/`
- **THEN** the pull request tier builds no Rust
