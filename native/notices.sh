#!/usr/bin/env bash
# Write a crate's dependency notices, which every platform wheel of that crate carries.
# Run from the repository root: bash native/notices.sh native/<crate>
set -euo pipefail

crate="${1:?usage: bash native/notices.sh native/<crate>}"
tools="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/native-tools"
cargo install --locked --version 0.9.3 --features cli --debug --root "$tools" cargo-about
export PATH="$tools/bin:$PATH"
cargo fetch --locked --manifest-path "$crate/Cargo.toml"
{
    cat LICENSE src/evermatter/_licenses/Apache-2.0.txt
    printf '\n'
    cargo about generate --frozen --fail --config native/about.toml --manifest-path "$crate/Cargo.toml" native/about.hbs
} > "$crate/THIRD-PARTY.txt"
