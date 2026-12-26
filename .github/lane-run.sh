set -eu
cd "$W"
export PYTHONPATH=src:benchmarks:tests:native EVERMATTER_DISABLE_EMBEDDINGS=1
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export CARGO_TARGET_DIR="$T/cargo" TMPDIR="$T/tmp"
mkdir -p "$TMPDIR"
cargo build --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
files=(src/evermatter/due_state.py src/evermatter/vault_store/foreign_commits.py)
restore() {
    for file in "${files[@]}"; do git show "HEAD:$file" > "$file"; done
}
trap restore EXIT
for file in "${files[@]}"; do git show "HEAD^:$file" > "$file"; done
python -m pytest -p conftest -q --tb=short --timeout=900 native/test_save_manifest_claims.py > "$T/before.log" 2>&1 || true
cat "$T/before.log"
restore
python -m pytest -p conftest -q --tb=short --timeout=900 native/test_save_manifest_claims.py > "$T/after.log" 2>&1 || true
python -m pytest -q --tb=short tests/test_artifact_role_projection.py tests/test_due_state_bulk_carriers.py tests/test_due_state_carriers.py tests/test_due_state_consumers.py tests/test_due_state_emission_capture.py tests/test_due_state_emission_sidecar.py tests/test_due_state_projection.py tests/test_due_state_serve_cost.py tests/test_due_state_serve_memo.py tests/test_due_state_stale_reuse.py tests/test_foreign_commits.py tests/test_ownership_review.py  >> "$T/after.log" 2>&1 || true
cat "$T/after.log"
test "$(grep -c 'AssertionError: the earlier claim was lost' "$T/before.log")" -eq 2
grep -q '^2 passed' "$T/after.log"
! grep -qE '[0-9]+ failed|[0-9]+ error' "$T/after.log"
