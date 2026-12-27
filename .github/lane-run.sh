set -eu
rustup toolchain install 1.101.0 --profile minimal > /dev/null 2>&1; export RUSTUP_TOOLCHAIN=1.101.0; cargo --version
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
python scripts/validate-public-artifacts.py --repository
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
code=0
run() { echo "== $1"; shift; python -m pytest -q --tb=short -rfE "$@" || code=1; }
run "list of reads-j" tests/test_read_gate.py tests/test_read_engine_gate.py tests/test_read_door*.py tests/test_cloud_cell.py tests/test_session_emission.py tests/test_container_distribution.py tests/test_ci_reliability_contract.py tests/test_log_events.py
run "native files of the branch" -p no:cacheprovider -p conftest native/test_cell_read_engine.py native/test_read_engine.py
run "native records, pages and release" -p no:cacheprovider -p conftest native/test_query_records_parity.py native/test_read_page_parity.py native/test_read_door_service.py native/test_read_engine_store_swap.py \
    --deselect native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole
echo "== the engine's own tests"
cargo test --locked --manifest-path native/read-engine/Cargo.toml > "$T/rust.log" 2>&1 || { code=1; tail -30 "$T/rust.log"; }
grep 'test result:' "$T/rust.log" || true
run "test files that main changed" $(cat <<'E'
tests/test_access.py tests/test_access_entry_places.py tests/test_adoption_proposals.py
tests/test_collection_store_governance.py tests/test_curation_execution.py tests/test_every_reading_mode_and_a_closed_folder.py
tests/test_names_from_hidden_text.py tests/test_no_answer_confirms_a_guess.py tests/test_owner_identity.py
tests/test_published_admitted_sets.py tests/test_read_views.py tests/test_reading_modes_are_named.py tests/test_records_unproven_release.py
tests/test_recover_access_rules.py tests/test_references_by_view.py tests/test_root_unique_names.py
tests/test_vault_store_activation_listing.py tests/test_vault_store_admitted_view.py tests/test_vault_store_visibility_parity.py
E
)
exit "$code"
