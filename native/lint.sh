#!/usr/bin/env bash
# Lints the read engine and its tests with the Rust version that rust-toolchain.toml pins.
set -euo pipefail
cd "$(dirname "$0")/.."
cargo clippy --locked --all-targets --manifest-path native/read-engine/Cargo.toml -- -D unused
