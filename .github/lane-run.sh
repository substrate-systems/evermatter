set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
"$EVERMATTER_READ_ENGINE_BINARY" --version
python scripts/validate-public-artifacts.py --repository
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
code=0
python -m pytest -q --tb=short tests/test_cell_read_comparison.py tests/test_cell_compare_effects.py tests/test_cell_comparison_health.py tests/test_cell_read_night.py tests/test_cloud_cell.py tests/test_read_door*.py tests/test_read_gate.py tests/test_read_engine_gate.py || code=1
python -m pytest -q -p no:cacheprovider -p conftest --tb=short -rfEs native/test_cell_read_engine.py || code=1
exit "$code"
