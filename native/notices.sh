#!/usr/bin/env bash
# Run from the repository root. Every platform wheel carries the same notices for the locked graph.
set -euo pipefail

crate=native/catalogue-read-model
tools="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/native-tools"
cargo install --locked --version 0.9.3 --features cli --debug --root "$tools" cargo-about
export PATH="$tools/bin:$PATH"
cargo fetch --locked --manifest-path "$crate/Cargo.toml"
{
    cat LICENSE src/evermatter/_licenses/Apache-2.0.txt
    printf '\n'
    cargo about generate --frozen --fail --manifest-path "$crate/Cargo.toml" "$crate/about.hbs"
} > "$crate/THIRD-PARTY.txt"
