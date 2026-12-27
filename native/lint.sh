#!/usr/bin/env bash
# Lints the read engine and its tests with the Rust version that the manifest declares, so one compile proves both.
set -euo pipefail
manifest="$(dirname "$0")/read-engine/Cargo.toml"
version=$(sed -n 's/^rust-version = "\(.*\)"$/\1/p' "$manifest")
rustup toolchain install "$version" --profile minimal --component clippy
cargo "+$version" clippy --locked --all-targets --manifest-path "$manifest" -- -D warnings
