#!/usr/bin/env bash
# Refuses a crate with a published security notice, a withdrawn version or a source other than crates.io, and a declared
# crate that no code uses. For x86-64 Linux. Run from the repository root: bash native/dependencies.sh
set -euo pipefail

manifest=native/read-engine/Cargo.toml
tools="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/native-dependencies"
mkdir -p "$tools"
fetch() { # repository, archive name, sha256
    curl -fsSL --retry 3 -o "$tools/$2.tar.gz" "https://github.com/$1/$2.tar.gz"
    echo "$3  $tools/$2.tar.gz" | sha256sum --check --quiet
    tar -xzf "$tools/$2.tar.gz" -C "$tools" --strip-components=1
}
fetch EmbarkStudios/cargo-deny/releases/download/0.22.3 cargo-deny-0.22.3-x86_64-unknown-linux-musl \
    f035cdae94653ba549241b4ef9e442b35649e9f7f5c1ee462381571763a9ff8c
fetch bnjbvr/cargo-machete/releases/download/v0.10.1 cargo-machete-v0.10.1-x86_64-unknown-linux-musl \
    785d381985140ffa172246d82089adeb7f2eb9c774d961c48f77a4494023afb5

# Both run, so that one fault does not hide another.
failed=0
"$tools/cargo-machete" "$(dirname "$manifest")" || failed=1
"$tools/cargo-deny" --locked --manifest-path "$manifest" --config native/deny.toml check advisories sources || failed=1
exit "$failed"
