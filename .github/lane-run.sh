export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export T=/tmp/ct; mkdir -p "$T"
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# Each failed test is written down when it fails, so that a step which reaches its time limit still names them.
mkdir -p "$T/plugin"
cat > "$T/plugin/lane_failures.py" <<'PY'
import os


def pytest_runtest_logreport(report):
    if not report.failed or "PYTEST_XDIST_WORKER" in os.environ:
        return
    with open(os.environ["LANE_FAILED"], "a", encoding="utf-8") as names:
        names.write(report.nodeid + "\n")
    with open(os.environ["LANE_FAILED"] + ".text", "a", encoding="utf-8") as text:
        last = "\n".join(report.longreprtext.splitlines()[-45:])
        text.write(f"--- {report.nodeid} [{report.when}]\n{last}\n")
PY
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
run() {  # run NAME SECONDS PYTEST-ARGS...
    local name=$1 seconds=$2; shift 2
    export LANE_FAILED="$T/failed-$name"
    step "$name" "$seconds" env PYTHONPATH="$PYTHONPATH:$T/plugin" python -m pytest -p lane_failures -q --tb=short -rs "$@"
    [ -f "$LANE_FAILED" ] || return 0
    sed "s/^/RED $name /" "$LANE_FAILED"
    head -c 60000 "$LANE_FAILED.text"
}
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same against the source of HEAD^
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD^ -- src
    run "$1-on-the-public-source" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD -- src
    worst=$kept
}
without_the_change() { git checkout -q HEAD^ -- src || exit 9; }
with_the_change() { git checkout -q HEAD -- src || exit 9; git status --short | head; }
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same without this change
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    without_the_change
    run "$1-without-the-change" 900 --timeout 300 "${names[@]}"
    with_the_change
    worst=$kept
}
new=tests/test_committed_save_keeps_its_answer.py
tests() {
    local name=$1 seconds=$2; shift 2
    run "$name" "$seconds" -n 4 "$@"
}
tests new 900 "$new"
kept=$worst
echo "=== the new tests without the change"
without_the_change
tests before 900 "$new"
replaced="leaves_the_due_list or owes_its_collection_no_record"
tests duebefore 300 tests/test_ownership_review.py tests/test_vault_store_served.py -k "$replaced"
with_the_change
worst=$kept
tests replaced 300 tests/test_ownership_review.py tests/test_vault_store_served.py -k "$replaced"
tests due 2400 tests/test_ownership_review.py tests/test_due_*.py tests/test_attention*.py tests/test_artifact_role_*.py \
    tests/test_collection_claims.py tests/test_source_backlog_projection.py tests/test_unreflected_outcomes.py
again due
tests guards 1200 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
touched="src/evermatter/collection_store/connection.py src/evermatter/collection_store/views.py src/evermatter/collection_store/writer.py
    src/evermatter/vault.py src/evermatter/vault_store/batch.py src/evermatter/vault_store/rederive.py src/evermatter/vault_store/write.py
    src/evermatter/writer_lease.py $new tests/test_resumable_source_commit_witness.py tests/test_vault_store_governed_writers.py
    src/evermatter/due_state.py tests/test_ownership_review.py tests/test_vault_store_served.py
    tests/test_collection_store_importer.py"
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $touched
step gate 600 python scripts/validate-public-artifacts.py --repository
tests records 6000 \
    tests/test_collection_store_*.py tests/test_records_bulk_upsert.py tests/test_derived_batch_receipts.py \
    tests/test_structured_file_migration.py tests/test_writer_lease.py tests/test_mutation_journal.py tests/test_command_surface_retry.py
again records
tests pages 8400 \
    tests/test_vault_store_*.py tests/test_vault.py tests/test_batch_payload_custody.py tests/test_media_publication_batch.py \
    tests/test_vault_folder_portability.py tests/test_resumable_source_commit_witness.py
again pages
# One test measures memory, and the interpreter of this runner is newer than that of the checks: the same test with theirs.
kept=$worst
UV_PROJECT_ENVIRONMENT="$T/python311" uv sync --frozen -q --python 3.11
(
    export VIRTUAL_ENV="$T/python311" PATH="$T/python311/bin:$PATH"
    python --version
    run memory311 300 tests/test_collection_store_importer.py -k "without_loading_the_source"
)
worst=$kept
exit "$worst"
