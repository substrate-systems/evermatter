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
tests() {
    local name=$1 seconds=$2; shift 2
    run "$name" "$seconds" -n 4 "$@"
}
tests writers 4200 \
    tests/test_vault_store_*writers.py tests/test_vault_store_import*.py tests/test_vault_store_re*.py tests/test_vault_store_write*.py \
    tests/test_vault_store_ad*.py tests/test_vault_store_ac*.py tests/test_vault_store_av*.py tests/test_vault_store_br*.py \
    tests/test_vault_store_c*.py tests/test_vault_store_d*.py tests/test_vault_store_gr*.py tests/test_vault_store_gu*.py tests/test_vault_store_lifecycle_kills.py \
    tests/test_vault_store_migration.py tests/test_vault_store_save_warm.py tests/test_vault_store_held.py
again writers
tests others 4200 \
    tests/test_vault.py tests/test_transactional_writes.py tests/test_structured_file_migration.py tests/test_relation_review*.py \
    tests/test_vault_folder_portability.py tests/test_media_publication_batch.py tests/test_batch_payload_custody.py \
    tests/test_resumable_source_commit_witness.py tests/test_writer_lease.py tests/test_kind_changing_move.py \
    tests/test_pooled_move_trash.py tests/test_reclassify_source.py tests/test_pooled_store_mode.py tests/test_graph_resolver_epoch.py \
    tests/test_semantic_lifecycle_writers.py tests/test_collection_store_writer*.py tests/test_collection_store_file_writers.py \
    tests/test_collection_store_service.py tests/test_collection_store_views.py tests/test_collection_store_release_cache.py
again others
exit "$worst"
