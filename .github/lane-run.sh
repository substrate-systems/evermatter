set -eu
M=native/read-engine/Cargo.toml
proof=$(mktemp -d)
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}"
export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native
export XDG_STATE_HOME="$proof/state" XDG_CONFIG_HOME="$proof/config" XDG_DATA_HOME="$proof/data"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
red() {
    label=$1
    shift
    echo "RUN $label WITHOUT THE CHANGE"
    result=0
    "$@" || result=$?
    echo "EXIT $label $result"
    [ "$result" = 1 ]
}
red python python -m pytest -q --tb=short -rfs tests/test_save_reply_contract.py -k malformed_save_reply
cargo build --release --locked --manifest-path "$M"
red rust python -m pytest -q -p conftest --tb=short -rfs native/test_save_protocol.py -k bad_save_frames_name_the_field
