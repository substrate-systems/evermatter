export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
new=tests/test_committed_save_keeps_its_answer.py
touched="src/evermatter/writer_lease.py src/evermatter/vault_store/rederive.py src/evermatter/collection_store/connection.py src/evermatter/collection_store/views.py src/evermatter/collection_store/writer.py src/evermatter/vault.py src/evermatter/vault_store/batch.py src/evermatter/vault_store/write.py"

echo "STEP 1: the new tests with the change"
python -m pytest -vv -rfs --tb=short "$new"
with=$?
echo "STEP 1 EXIT $with"

echo "STEP 1B: the test of a full disk without its condition"
python - <<'PY'
import pathlib
file = pathlib.Path("src/evermatter/collection_store/connection.py")
text = file.read_text("utf-8")
condition = """
                        and getattr(error.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_FULL):"""
assert text.count(condition) == 1
file.write_text(text.replace(condition, "):"), "utf-8")
PY
python -m pytest -vv -rfs --tb=short "$new" -k full_disk
echo "STEP 1B EXIT $?"
git checkout -q HEAD -- src

echo "STEP 2: the new tests against the source before the change"
git cat-file -e HEAD^ && git checkout -q HEAD^ -- src && git diff --cached --stat
python -m pytest -vv -rfs --tb=short "$new"
echo "STEP 2 EXIT $?"
git checkout -q HEAD -- src
git status --short | head

echo "STEP 3: the test modules of the touched files"
python -m pytest -q -rfE --tb=short -n 4 \
    tests/test_collection_store_*.py tests/test_vault_store_*.py tests/test_vault.py \
    tests/test_batch_payload_custody.py tests/test_media_publication_batch.py tests/test_vault_folder_portability.py \
    tests/test_resumable_source_commit_witness.py tests/test_writer_lease.py tests/test_mutation_journal.py \
    tests/test_command_surface_retry.py tests/test_due_state_bulk_carriers.py tests/test_records_bulk_upsert.py tests/test_derived_batch_receipts.py tests/test_structured_file_migration.py
modules=$?
echo "STEP 3 EXIT $modules"

echo "STEP 4: the repository-wide guard modules"
python -m pytest -q -rfE --tb=short -n 4 $(grep '^tests/' tests/pr_guard_modules.txt)
guards=$?
echo "STEP 4 EXIT $guards"

echo "STEP 5: lint and the public-artifact gate"
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
uvx --from "ruff${version:+==$version}" ruff check $touched "$new" tests/test_resumable_source_commit_witness.py tests/test_vault_store_governed_writers.py
echo "STEP 5 EXIT ruff $?"
python scripts/validate-public-artifacts.py --repository 2>&1 | tail -20
echo "STEP 5 EXIT gate ${PIPESTATUS[0]}"
[ "$with" = 0 ] && [ "$modules" = 0 ] && [ "$guards" = 0 ]
