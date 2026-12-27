set -eu
export CARGO_TARGET_DIR="$T/target"
code=0
# The compiler that the crate declares must build it too.
declared=$(sed -n 's/^rust-version = "\(.*\)"/\1/p' native/read-engine/Cargo.toml)
if command -v rustup > /dev/null; then
    began=$SECONDS
    if rustup toolchain install "$declared" --profile minimal > "$T/rustup.log" 2>&1; then
        echo "TOOLCHAIN $declared in $((SECONDS - began)) s"; began=$SECONDS
        if cargo "+$declared" check --locked --manifest-path native/read-engine/Cargo.toml > "$T/declared.log" 2>&1; then echo "DECLARED RUST $declared BUILDS in $((SECONDS - began)) s"; else echo "DECLARED RUST $declared FAILS"; tail -30 "$T/declared.log"; code=1; fi
    else echo "DECLARED RUST not checked"; tail -3 "$T/rustup.log"; fi
else echo "DECLARED RUST not checked: no rustup"; fi
exit "$code"
