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

cargo build --locked --tests --manifest-path "$manifest"
echo "COMPILED seconds=$SECONDS"
run crate cargo test --locked --manifest-path "$manifest"

cargo build --locked --manifest-path "$manifest"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
run python-boundaries python -m pytest -q -rfE --tb=short -n 3 \
    tests/test_pack_export_boundary.py tests/test_bin_boundary.py tests/test_move_boundary.py \
    tests/test_classify_boundary.py tests/test_save_audit.py tests/test_save_audit_kept.py \
    tests/test_save_route.py tests/test_save_rebuild.py tests/test_scaffold_no_leak.py tests/test_read_engine_literals.py \
    tests/test_write_conformance.py tests/test_save_place.py tests/test_foreign_commits.py
run save-parity python -m pytest -p conftest -q -rfE --tb=short -n 3 --dist worksteal \
    native/test_pack_export.py native/test_lifecycle_saves.py native/test_move_saves.py \
    native/test_note_classify.py native/test_note_hub.py native/test_save_bin.py native/test_save_move.py \
    native/test_save_original.py native/test_save_targets.py native/test_save_route.py native/test_save_protocol.py \
    native/test_save_commit_hostile.py native/test_plan_progress_parity.py native/test_derive_rows.py
exit "$status"
