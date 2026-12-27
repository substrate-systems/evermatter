set -uo pipefail

cd "$W"
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_DISABLE_EMBEDDINGS=1
export CARGO_TARGET_DIR="$T/rust"
manifest=native/read-engine/Cargo.toml
red=0

section() {
    local name=$1 status timer log
    shift
    log="$T/$name.log"
    echo "=== $name ==="
    (while sleep 45; do echo "$name still running (${SECONDS}s elapsed)"; done) &
    timer=$!
    "$@" 2>&1 | tee "$log"
    status=${PIPESTATUS[0]}
    kill "$timer"
    wait "$timer" 2>/dev/null || true
    echo "$name exit $status"
    return "$status"
}

mutant() {
    local name=$1 file=$2 original=$3 changed=$4 case_id=$5 status=0
    cp "$file" "$T/$name.before" || return 1
    python - "$file" "$original" "$changed" <<'PYEDIT' || return 1
from pathlib import Path
import sys

file, before, after = sys.argv[1:]
path = Path(file)
source = path.read_text()
assert source.count(before) == 1, (file, before)
path.write_text(source.replace(before, after, 1))
PYEDIT
    section "$name" python -m pytest -rfs --tb=short "$case_id" || status=$?
    cp "$T/$name.before" "$file" || return 1
    test "$status" = 1 && grep -q '^FAILED ' "$T/$name.log" && grep -q '1 failed' "$T/$name.log"
}

mutant red-lookup src/evermatter/read_door_shadow.py \
    'if files_explain or (files_may_have_moved and not served and (found or beyond)):' \
    'if False:' \
    'tests/test_read_door_lookups.py::test_a_folder_whose_files_change_all_the_time_is_not_compared[written all the time]' || red=1
mutant red-lookup-fields src/evermatter/reply_judge.py \
    '(TRUTH_FIELDS | _FIELDS | _LOOKUP_FIELDS | own).union(' \
    '(TRUTH_FIELDS | _FIELDS).union(' \
    'tests/test_read_door_lookups.py::test_the_names_of_a_lookups_fields_are_known_and_the_owners_are_not' || red=1
mutant red-audit-sidecar src/evermatter/read_door_serve.py \
    'files = {name: read_engine_client.file_identity(path) for name, path in paths if path.exists()}' \
    'files = {path.name: read_engine_client.file_identity(path) for _, path in paths if path.exists()}' \
    'tests/test_read_door_lookups.py::test_an_audit_gets_the_files_and_the_search_that_its_checks_read[the indexes]' || red=1
section door python -m pytest -rfs --tb=short tests/test_read_door_*.py || red=1
section closed-python python -m pytest -rfs --tb=short tests/test_closed_folders_in_replies.py || red=1

if section build cargo build --locked --manifest-path "$manifest"; then
    export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
    section crate cargo test --locked --manifest-path "$manifest" || red=1
    section native-door python -m pytest -rfs --tb=short -p conftest native/test_read_door_lookups.py || red=1
    section upkeep-parity python -m pytest -rfs --tb=short -p conftest -n 3 \
        native/test_audit_*parity.py native/test_curation_read_parity.py \
        native/test_review_item_parity.py native/test_review_queue_parity.py \
        native/test_review_parity.py native/test_review_imports_parity.py \
        native/test_relation_queue_parity.py native/test_plan_progress_parity.py \
        native/test_upkeep_parity.py native/test_drawn_compilation.py \
        native/test_drawn_audit.py native/test_drawn_audit_recurring.py native/test_drawn_review.py || red=1
    echo '=== Duplicate order with independent hash seeds ==='
    for seed in 1 4; do
        PYTHONHASHSEED="$seed" section "duplicates-$seed" python -m pytest -rfs --tb=short -p conftest \
            native/test_audit_indexes_parity.py::test_the_pages_that_hold_the_same_bytes || red=1
    done
else
    echo 'No crate or native parity tests ran because the binary did not build.'
    red=1
fi

. infra/tool-versions.env
section openspec node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- || red=1
exit "$red"
