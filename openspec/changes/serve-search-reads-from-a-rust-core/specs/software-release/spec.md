## ADDED Requirements

### Requirement: Rust builds run only for changes under the crates

The pull request tier SHALL build the Rust crates, and SHALL run the cargo tests and the both-engine tests, only when a pull request changes files under `native/`. A scheduled workflow that the read-core programme owns SHALL run them on `main`. Pushes to `main` SHALL NOT run them. No release SHALL ship the read child until a later change adds its distribution.

#### Scenario: A pull request that changes no Rust

- **WHEN** a pull request changes Python files only
- **THEN** the pull request tier builds no Rust, and the next scheduled run on `main` runs the both-engine tests

#### Scenario: A release while the read child is a spike

- **WHEN** a release is built from a `main` that holds the read child's crate
- **THEN** no release artifact contains the read child
