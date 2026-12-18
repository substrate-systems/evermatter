## ADDED Requirements

### Requirement: The read child ships in a companion distribution at the release's exact version

The read child's binary SHALL ship in the companion distribution `evermatter-native`, built with maturin as a binary, with wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The main distribution SHALL stay a pure wheel whose sdist needs no Rust toolchain, and SHALL NOT declare the companion in its lock.

#### Scenario: The release builds the companion like the main distribution

- **WHEN** a release builds its artifacts
- **THEN** the companion builds on a per-platform matrix under the same recovery, attestation and qualification rules as the main distribution, with the licence notices of its linked crates

#### Scenario: A plain install needs no Rust

- **WHEN** someone installs the main distribution, or runs `uv sync` in a checkout
- **THEN** no Rust toolchain is needed, and every vault serves on `python`

### Requirement: The kernel module in the companion links no SQLite

The companion wheel SHALL carry the governance kernel's PyO3 module beside the read child's binary. A release check SHALL fail when the kernel module links any SQLite symbol.

#### Scenario: A kernel build that pulls in SQLite

- **WHEN** a dependency change makes the kernel module link `sqlite3_` symbols
- **THEN** the release check fails, and the companion is not published

### Requirement: Every install path adds the companion only where a wheel matches

The managed install and every image SHALL install `evermatter-native` pinned to the release's exact version, only when a published companion wheel matches the platform, and SHALL never build it from source. Images SHALL install it from the release's own wheels. Every shipped install line SHALL be pinned to the release.

#### Scenario: A platform without a companion wheel

- **WHEN** the managed install runs on a platform that has no companion wheel
- **THEN** it installs the pure distribution, and a vault set to `rust` serves on `python` with the reason `not_installed`

### Requirement: Rust builds run only for changes under the crates

The pull request tier SHALL build the Rust crates, and SHALL run the cargo tests and the both-engine tests, only when a pull request changes files under `native/`. Every push to `main` SHALL build them and run those tests.

#### Scenario: A pull request that changes no Rust

- **WHEN** a pull request changes Python files only, none of them a ported module
- **THEN** the pull request tier builds no Rust

### Requirement: A change to a ported module carries its Rust counterpart

A data file SHALL list each ported Python module and its Rust counterpart. A pure-Python test SHALL fail a pull request that changes a listed module without its counterpart. The test SHALL read changed paths only and SHALL build no Rust. Until the cut-over, the test SHALL also run as a merge check.

#### Scenario: A governance change without its Rust pair

- **WHEN** a pull request changes a ported governance module and nothing under its Rust counterpart
- **THEN** the paired-change test fails the pull request, and no Rust build runs for that check
