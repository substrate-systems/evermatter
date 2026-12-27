cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() {
  echo "=== $1"; shift
  rm -rf "$T/bt"
  python -m pytest -q -rA -n 4 --durations 8 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1
  grep -E "^(PASSED|FAILED|ERROR) tests|^[0-9]+ (passed|failed)|s call " "$T/out" | grep -vE "^PASSED tests/test_(vault_store_[a-q]|managed|agent|collection|mem|ci|epi)" | cut -c1-260
  grep -E "^E  " "$T/out" | cut -c1-600 | head -60
}
python - <<'PY'
import sqlite3
print("sqlite", sqlite3.sqlite_version, "secure_delete", sqlite3.connect(":memory:").execute("PRAGMA secure_delete").fetchone())
PY
git diff --stat HEAD^ HEAD -- src
git checkout -q HEAD^ -- src || exit 9
run before -o timeout=180 -k "not durable_step" tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py
git checkout -q HEAD -- src || exit 9
git status --short | head -5
run after tests/test_vault_store_rollback_stops.py tests/test_cell_store_interrupted.py
run neighbours -o timeout=180 tests/test_vault_store_migration.py tests/test_vault_store_marker.py tests/test_vault_store_availability.py tests/test_vault_store_mode.py tests/test_vault_store_default_migration.py tests/test_cell_store.py tests/test_cell_store_collections.py tests/test_cell_store_protocol.py tests/test_managed_collections_migration.py tests/test_collection_store_migration.py tests/test_log_events.py
run others -o timeout=180 -k "roll" tests/test_media_allowance_projection.py tests/test_records_from_saved_files.py tests/test_sensitivity_lineage.py tests/test_vault_store_admission_batches.py tests/test_vault_store_canonicity.py tests/test_vault_store_corpus_scans.py tests/test_vault_store_graph_readers.py tests/test_vault_store_page_admission.py tests/test_vault_store_projector.py tests/test_vault_store_read_write.py tests/test_vault_store_rederive.py tests/test_vault_store_resident_corpus.py tests/test_vault_store_scope_sets.py
run guards -o timeout=180 $(grep -v '^#' tests/pr_guard_modules.txt)
echo "=== spec gate"
source infra/tool-versions.env; export OPENSPEC_VERSION
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -5
