set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
"$EVERMATTER_READ_ENGINE_BINARY" --version
ls -l "$EVERMATTER_READ_ENGINE_BINARY"
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
code=0
python -m pytest -q -s -p no:cacheprovider -p conftest --tb=short -rfEs native/test_review_cell_a.py || code=1
python -m pytest -q -p no:cacheprovider -p conftest --tb=short -rfEs --durations=6 native/test_cell_read_engine.py || code=1
exit "$code"
