export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
new=tests/test_store_save_proof.py
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
tests() {
    local name=$1 seconds=$2; shift 2
    step "$name" "$seconds" python -m pytest -q -rfEs --tb=short -n 4 "$@"
}
tests proof 900 "$new"
tests settling 900 tests/test_store_save_settling.py
tests audit 900 tests/test_save_audit_expiry.py tests/test_save_audit_kept.py tests/test_save_settlement.py tests/test_save_route_opening.py
tests answers 600 tests/test_committed_save_keeps_its_answer.py
kept=$worst

echo "=== without the look at the transaction before the row"
python - <<'PY'
import pathlib
file = pathlib.Path("src/evermatter/save_token.py")
text = file.read_text("utf-8")
condition = "    if not tx.in_transaction:\n"
assert text.count(condition) == 1
file.write_text(text.replace(condition, "    if False:\n"), "utf-8")
PY
tests unlooked 300 "$new" -k "ends_the_transaction"
git checkout -q HEAD -- src

echo "=== the new tests against the source before the change"
git checkout -q HEAD^ -- src
tests before 900 "$new" -k "stops_at_its_commit"
git checkout -q HEAD -- src
git status --short | head
worst=$kept

tests conformance 900 tests/test_write_conformance.py
tests modules 2700 \
    tests/test_collection_store_*.py tests/test_vault_store_*.py tests/test_vault.py tests/test_store_second_writer.py \
    tests/test_batch_payload_custody.py tests/test_media_publication_batch.py tests/test_vault_folder_portability.py \
    tests/test_resumable_source_commit_witness.py tests/test_writer_lease.py tests/test_mutation_journal.py \
    tests/test_command_surface_retry.py tests/test_due_state_bulk_carriers.py tests/test_records_bulk_upsert.py \
    tests/test_derived_batch_receipts.py tests/test_structured_file_migration.py
tests guards 900 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $(git diff --name-only HEAD^ HEAD -- '*.py')
step gate 600 python scripts/validate-public-artifacts.py --repository
exit "$worst"
