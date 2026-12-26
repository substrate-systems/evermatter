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
    echo "END $label exit=$rc"
    if (( rc != 0 )); then status=1; fi
}

cargo build --locked --tests --manifest-path "$manifest"
cat > "$T/fixture-repair.patch" <<'PATCH'
diff --git a/native/read-engine/src/save/canonical.rs b/native/read-engine/src/save/canonical.rs
index 30bdec7139..51d716f35c 100644
--- a/native/read-engine/src/save/canonical.rs
+++ b/native/read-engine/src/save/canonical.rs
@@ -832,7 +832,8 @@ pub(super) mod tests {
         store
             .execute_batch(
                 "CREATE TABLE store_held(path); CREATE TABLE store_derivation_queue(path, failed_code);
-                 CREATE TABLE store_projection_queue(operation, path, from_path)",
+                 CREATE TABLE store_projection_queue(operation, path, from_path);
+                 CREATE TABLE store_meta(key, value); CREATE TABLE sensitivity_owed(key)",
             )
             .unwrap();
         assert_eq!(free(&store, &page(PROJECTS)), Ok(()));
@@ -840,6 +841,7 @@ pub(super) mod tests {
             ("store_held VALUES (?1)", Refusal::PathHeld),
             ("store_derivation_queue VALUES (?1, 'BROKEN')", Refusal::PathFailed),
             ("store_projection_queue VALUES ('move', ?1, NULL)", Refusal::MovePending),
+            ("sensitivity_owed VALUES (?1)", Refusal::LineageOwed),
         ] {
             store.execute_batch("SAVEPOINT one").unwrap();
             store.execute(&format!("INSERT INTO {row}"), [PROJECTS]).unwrap();
diff --git a/native/read-engine/src/save/lineage.rs b/native/read-engine/src/save/lineage.rs
index 1346fd5b59..4f257c7eb8 100644
--- a/native/read-engine/src/save/lineage.rs
+++ b/native/read-engine/src/save/lineage.rs
@@ -267,6 +267,7 @@ mod tests {
                  CREATE TABLE store_meta(key TEXT PRIMARY KEY, value TEXT);
                  CREATE TABLE scope_set_queue(path TEXT PRIMARY KEY);
                  CREATE TABLE store_pages(path TEXT PRIMARY KEY);
+                 CREATE TABLE store_derivation_queue(path TEXT PRIMARY KEY);
                  CREATE TABLE item_rows(row_id, collection_id);
                  INSERT INTO sensitivity_items(key) VALUES ('{PAGE}'), ('Notes/Story.md'), ('Notes/Tale.md'), ('/row/r9'), ('Notes/Rope.md');
                  INSERT INTO store_pages VALUES ('{PAGE}'), ('Notes/Story.md'), ('Notes/Tale.md'), ('Notes/Rope.md');
PATCH
git apply --reverse "$T/fixture-repair.patch"
for case_name in \
    save::canonical::tests::a_registry_that_waits_is_left_alone \
    save::lineage::tests::the_names_of_a_store_follow_this_rule_or_the_save_is_pythons
do
    log="$T/${case_name##*::}.log"
    rc=0
    echo "BEGIN before $case_name"
    cargo test --locked --manifest-path "$manifest" "$case_name" -- --exact > "$log" 2>&1 || rc=$?
    cat "$log"
    if (( rc == 0 )) || ! grep -Fq '0 passed; 1 failed;' "$log"; then status=1; fi
    echo "END before $case_name exit=$rc"
done
git apply "$T/fixture-repair.patch"
git diff --exit-code

run crate cargo test --locked --manifest-path "$manifest"

cargo build --locked --manifest-path "$manifest"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
run python-boundaries python -m pytest -q -rA --tb=short -n 3 \
    tests/test_pack_export_boundary.py tests/test_domain_packs_export.py tests/test_bin_boundary.py \
    tests/test_move_boundary.py tests/test_classify_boundary.py tests/test_save_audit.py \
    tests/test_save_audit_kept.py tests/test_save_route.py tests/test_domain_packs_surface.py \
    tests/test_scaffold_no_leak.py tests/test_read_engine_literals.py tests/test_write_conformance.py \
    tests/test_save_place.py
run save-parity python -m pytest -p conftest -v --tb=short -n 3 --dist worksteal \
    native/test_pack_export.py native/test_packs_parity.py native/test_pack_switch.py \
    native/test_lifecycle_saves.py native/test_move_saves.py native/test_note_classify.py \
    native/test_save_bin.py native/test_save_move.py native/test_reclass_parity.py \
    native/test_schema_binding.py native/test_schema_saves.py native/test_save_original.py \
    native/test_evidence_file_saves.py native/test_source_file_saves.py
run read-parity python -m pytest -p conftest -v --tb=short -n 3 --dist worksteal \
    native/test_connect_parity.py native/test_browse_parity.py native/test_address_parity.py \
    native/test_dataset_parity.py native/test_drift_parity.py native/test_suggest_parity.py \
    native/test_plan_progress_parity.py native/test_review_parity.py native/test_record_review.py
run pack-chain python -m pytest -p conftest -v --tb=short -n 2 native/test_pack_chain.py

cargo build --release --locked --manifest-path "$manifest"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
run served-saves python -m pytest -p conftest -v --tb=short -n 3 --dist worksteal \
    -k 'manage_memory_file or add_record' native/test_served_saves.py
exit "$status"
