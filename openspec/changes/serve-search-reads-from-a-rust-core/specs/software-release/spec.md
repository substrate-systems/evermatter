## ADDED Requirements

### Requirement: The read core ships in a companion distribution at the release's exact version

The read-core binary SHALL ship in the companion distribution `evermatter-native`, built with maturin as a binary, with wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. The main distribution SHALL stay a pure wheel whose sdist needs no Rust toolchain, and SHALL NOT declare the companion in its lock.

#### Scenario: The release builds the companion like the main distribution

- **WHEN** a release builds its artifacts
- **THEN** the companion builds on a per-platform matrix under the same recovery, attestation and qualification rules as the main distribution, with the licence notices of its linked crates

#### Scenario: A plain install needs no Rust

- **WHEN** someone installs the main distribution, or runs `uv sync` in a checkout
- **THEN** no Rust toolchain is needed, and every vault serves on `python`

### Requirement: Every install path adds the companion only where a wheel matches

The managed install and every image SHALL install `evermatter-native` pinned to the release's exact version, only when a published companion wheel matches the platform, and SHALL never build it from source. Images SHALL install it from the release's own wheels. Every shipped install line SHALL be pinned to the release.

#### Scenario: A platform without a companion wheel

- **WHEN** the managed install runs on a platform that has no companion wheel
- **THEN** it installs the pure distribution, and a vault set to `rust` serves on `python` with the reason `not_installed`

### Requirement: Pull requests that touch the shared read paths prove engine parity

The pull request tier SHALL build the read core and SHALL run the engine differential test and the `rust` canary run when a pull request touches the read core or the Python read paths that the engines share. Every push to `main` SHALL run them.

#### Scenario: A change to the lexical store alone

- **WHEN** a pull request changes `lexstore.py` and nothing under `native/`
- **THEN** the pull request tier builds the core and runs the differential test
