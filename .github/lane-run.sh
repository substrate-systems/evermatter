set -eu
export M=native/read-engine/Cargo.toml CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR="$T/target"
export PYTHONPATH=src:tests:benchmarks:native HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
export EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
mkdir -p "$T" /tmp/ct
export TMPDIR=/tmp/ct PYTHONDONTWRITEBYTECODE=1
uv sync --frozen --extra embeddings-onnx
uv pip install onnx==1.23.0
python scripts/validate-public-artifacts.py --repository
cargo build --locked --manifest-path "$M" --release

target=src/evermatter/read_door_recall.py
cp "$target" "$T/recall.py"
restore() { cp "$T/recall.py" "$target"; }
trap restore EXIT
sed -i 's/if not read_door.in_door() and read_engine_query.block_rows() is not None:/if False:/' "$target"
recall() {
    python -m pytest -p conftest -q -s --tb=short -rfs native/test_recall_parity.py \
        -k 'test_the_engine_adds_each_part_of_a_recall_as_python_does and cell'
}
fail=0
if recall >"$T/recall-red.log" 2>&1; then
    echo "Worker recall regression did not go red"
    fail=1
else
    tail -30 "$T/recall-red.log"
    if ! grep -Eq '^FAILED native/test_recall_parity.py::test_the_engine_adds_each_part_of_a_recall_as_python_does.*recall_state_behind' "$T/recall-red.log"; then fail=1; fi
fi
restore
trap - EXIT
recall || fail=1
exit "$fail"
