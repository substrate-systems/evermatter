#!/usr/bin/env bash
set -euo pipefail
cd "$W"
export CARGO_TARGET_DIR="$T/target"
export PYTHONPATH=src:tests:benchmarks:native
manifest=native/read-engine/Cargo.toml
uv sync --frozen --python 3.13 -q
python --version

status=0
run() {
    local label=$1 rc=0
    shift
    echo "BEGIN $label"
    "$@" || rc=$?
    echo "END $label exit=$rc seconds=$SECONDS"
    if (( rc != 0 )); then status=1; fi
}

cargo build --locked --manifest-path "$manifest"
echo "COMPILED seconds=$SECONDS"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
run python-boundaries python -m pytest -q -rfE --tb=short -n 3 tests/test_save_audit.py tests/test_write_conformance.py tests/test_read_engine_literals.py
run save-parity python -m pytest -p conftest -q -rfE --tb=short -n 3 --dist worksteal \
    native/test_pack_export.py native/test_lifecycle_saves.py native/test_move_saves.py \
    native/test_note_classify.py native/test_save_bin.py native/test_save_targets.py native/test_derive_rows.py
exit "$status"
