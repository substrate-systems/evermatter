export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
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
new=tests/test_store_save_proof.py
tests() {
    local name=$1 seconds=$2; shift 2
    run "$name" "$seconds" -n 4 "$@"
}
tests proof 900 "$new"
tests settling 900 tests/test_store_save_settling.py
tests audit 900 tests/test_save_audit_expiry.py tests/test_save_audit_kept.py tests/test_save_settlement.py tests/test_save_route_opening.py
tests answers 600 tests/test_committed_save_keeps_its_answer.py
tests claims 1500 tests/test_write_intake_late_settle.py tests/test_write_intake_sweep.py tests/test_write_intake_redeem.py
tests place 600 tests/test_save_place.py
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
tests claimsbefore 900 tests/test_write_intake_late_settle.py \
    -k "is_not_written_again or reads_that_save or gives_the_save_back or make_the_same_save_once"
git checkout -q HEAD -- src
git status --short | head
worst=$kept

for name in proof settling audit answers claims place; do again $name; done
tests guards 900 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $(git diff --name-only HEAD^ HEAD -- '*.py')
step gate 600 python scripts/validate-public-artifacts.py --repository
tests conformance 900 tests/test_write_conformance.py
tests intake 2400 $(ls tests/test_write_intake*.py tests/test_save_route*.py tests/test_capture_contention*.py tests/test_cloud_kept_save.py \
    | grep -v -e late_settle -e intake_sweep -e intake_redeem -e route_opening)
again intake
tests modules 3000 \
    tests/test_store_second_writer.py tests/test_writer_lease.py tests/test_mutation_journal.py tests/test_command_surface_retry.py \
    tests/test_vault_store_write_path.py tests/test_vault_store_rederive.py tests/test_vault_store_redeem.py \
    tests/test_vault_store_read_write.py tests/test_vault_store_lifecycle_writers.py tests/test_vault_store_governed_writers.py \
    tests/test_vault_store_binary_writers.py tests/test_collection_store_writer.py tests/test_collection_store_writer_regressions.py \
    tests/test_collection_store_file_writers.py tests/test_collection_store_release_cache.py tests/test_collection_store_views.py \
    tests/test_resumable_source_commit_witness.py tests/test_records_bulk_upsert.py tests/test_derived_batch_receipts.py \
    tests/test_batch_payload_custody.py tests/test_media_publication_batch.py tests/test_vault.py
again modules
exit "$worst"
